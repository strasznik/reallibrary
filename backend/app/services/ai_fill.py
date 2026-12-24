"""New comics filled in by the AI: metadata comes from the file name first, then the AI;
ComicVine only when asked for (the "Match on ComicVine" button, Admin -> Updates).

The job ``ai_fill`` takes library comics and manga (never the Dump: a file there may still be trashed) that no
source has filled yet, asks the AI once per comic (ai.suggest: file name, folder, what is known, the cover) and
fills only what is EMPTY and not edited by hand: title, year, month, publisher, description, writers and artists.
Series and number stay as the file name gave them (they decide the series and the folder). An answer the AI
itself is not sure about (confidence under MIN_CONFIDENCE) changes nothing. Each comic is tried once: its
meta_status becomes "ai" (filled) or "ai_unsure"; "Match on ComicVine" still works on it.

0.46: with ``metadata_order`` "ai_first" (default) the AI answers first (with the web search
step of services/web_search.py when it leaves the year, publisher or summary open or is unsure); ComicVine (the
AI-checked pick of services/ai_comicvine.py, only with ``comicvine_auto``) is asked after it only for a comic
``needs_comicvine`` names, and fills only what is still empty. "comicvine_first" keeps the order before 0.46.
"""

import json

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from ..models import KIND_BOOK, KIND_COMIC, KIND_MANGA, Comic, Library
from . import isbn as isbn_svc

MIN_CONFIDENCE = 0.4
# 0.45: the last provider of the chain could not be reached (e.g. LM Studio switched off:
# otherwise every run fails many comics): the run stops at once, no comic fails, and the automatic fill waits this long
# before it runs again
UNAVAILABLE_BACKOFF = 1800.0
_unavailable_until = 0.0  # time.monotonic(); memory only: a restart tries again at once
AI_KINDS = (KIND_COMIC, KIND_MANGA)
DONE, UNSURE = "ai", "ai_unsure"


# 0.29: "the AI works better for types other than issue": who filled a new comic first was chosen per format
# (setting ``metadata_source``). 0.46: one order for every format, the setting
# ``metadata_order``: "ai_first" (default: the AI with its web search fills the comic; ComicVine only for what it
# left open, see ``needs_comicvine``) or "comicvine_first" (the order before 0.46: ComicVine's match first, then
# the AI for what it cannot find). ``migrations._metadata_order`` turned the old per-format keys into it.
ORDERS = ("ai_first", "comicvine_first")
AI_FIRST, COMICVINE_FIRST = ORDERS
# the per-format keys of 0.29 (only the migration reads them now)
METADATA_FORMATS = ("issue", "one_shot", "annual", "tpb", "omnibus", "story_arc", "manga")
# Books (0.29, "by name and AI"): never ComicVine; the file name (and the book's own metadata), then the AI
BOOK_SOURCES = ("filename_ai", "filename")
BOOK_WAIT = "ai_wait"  # library.BOOK_AI_WAIT
# 0.46: the AI first, ComicVine after it only when the comic still misses one of these once the AI's answer is in
# (the facts ComicVine knows best and a file name rarely gives: the year, the publisher, a writer), or when the AI
# was unsure (its answer under MIN_CONFIDENCE: status "ai_unsure", nothing filled). A missing title (most single
# issues have none), artist or description alone never asks ComicVine.
CV_KEY_FIELDS = ("year", "publisher", "writer")


def metadata_order(db: Session) -> str:
    from ..settings_store import get_setting

    value = get_setting(db, "metadata_order")
    return value if value in ORDERS else AI_FIRST


def ai_available(db: Session) -> bool:
    """The automatic AI fill can run: "AI fills new comics and books" (``auto_ai_fill``, 0.46: was
    ``auto_ai``) is on and at least one provider is switched on."""
    from ..settings_store import get_setting

    return bool(get_setting(db, "auto_ai_fill")) and bool(providers_for(db))


TURNED_OFF = "Stopped: the automatic AI was switched off"


def turned_off(db: Session, ctx, key: str = "auto_ai_fill"):
    """For an automatic AI job: a check, made between two items, whether its switch ``key`` was switched off since the
    run began. The user's own runs go on."""
    from ..settings_store import get_setting
    from .ai_failures import user_started

    watched = bool(get_setting(db, key)) and not user_started(ctx)
    return lambda: watched and not get_setting(db, key)


def ai_first_formats(db: Session) -> list[str]:
    """Formats the AI fills first (the automatic ComicVine job leaves their pending comics to it): every format
    with "ai_first", none with "comicvine_first"; [] when no AI can run (then ComicVine takes every format, as
    before 0.29)."""
    from ..models import FORMATS

    if not ai_available(db) or metadata_order(db) != AI_FIRST:
        return []
    return list(FORMATS)


def needs_comicvine(comic: Comic) -> list[str]:
    """0.46: after the AI's fill, why ComicVine is still worth asking: ["unsure"] when the AI was unsure, else the
    key fields (CV_KEY_FIELDS) the comic still has empty and the user did not lock; [] = not asked."""
    from .library import locked_fields

    if comic.meta_status == UNSURE:
        return ["unsure"]
    locked = locked_fields(comic)
    try:
        creators = json.loads(comic.creators_json or "{}")
    except ValueError:
        creators = {}
    creators = creators if isinstance(creators, dict) else {}
    have = {"year": bool(comic.year), "publisher": not _empty(comic.publisher_name),
            "writer": bool(creators.get("writer") or creators.get("author"))}
    lock = {"year": "year", "publisher": "publisher_name", "writer": "creators"}
    return [f for f in CV_KEY_FIELDS if not have[f] and lock[f] not in locked]


def waiting_statuses(auto_comicvine: bool) -> list[str]:
    """Never filled: "pending" (no ComicVine yet) when ComicVine does not run on its own, and what ComicVine could
    not find ("unmatched")."""
    return ["unmatched"] if auto_comicvine else ["pending", "unmatched"]


def is_book(comic: Comic) -> bool:
    return comic.library is not None and comic.library.kind == KIND_BOOK and not comic.library.is_dump


def is_waiting(comic: Comic, auto_comicvine: bool, ai_first: list[str] | tuple = ()) -> bool:
    """A candidate of the AI fill: never filled, a "pending" comic of a format the AI fills first, or a book
    waiting for the AI."""
    if is_book(comic):
        return comic.meta_status == BOOK_WAIT and not comic.book_id and comic.file_role != "attachment"
    return comic.meta_status in waiting_statuses(auto_comicvine) \
        or (comic.meta_status == "pending" and comic.format in ai_first)


def candidates_query(auto_comicvine: bool, ai_first: list[str] | tuple = ()) -> Select:
    from sqlalchemy import and_, or_

    libs = select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_(True), Library.kind.in_(AI_KINDS))
    book_libs = select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_(True),
                                         Library.kind == KIND_BOOK)
    waiting = Comic.meta_status.in_(waiting_statuses(auto_comicvine))
    if ai_first:
        waiting = or_(waiting, and_(Comic.meta_status == "pending", Comic.format.in_(list(ai_first))))
    comics = and_(Comic.library_id.in_(libs), waiting)
    # 0.29: books waiting for the AI (their main file only: other formats share the result, attachments never ask)
    books = and_(Comic.library_id.in_(book_libs), Comic.meta_status == BOOK_WAIT, Comic.file_role != "attachment",
                 Comic.format != "attachment")
    return select(Comic).where(or_(comics, books),
                               Comic.missing.is_(False), Comic.trashed.is_(False), Comic.error.is_(None),
                               Comic.book_id.is_(None))


def providers_for(db: Session) -> list[dict]:
    """The settings ai.suggest needs, for every switched-on provider in the admin's priority order (the job
    starts with the first and falls back to the next ones, ai.ProviderChain); [] when no AI is configured or
    switched on. A switched-off provider is never in the list."""
    from ..settings_store import enabled_ai_providers, get_setting, provider_chain

    if not enabled_ai_providers(db):
        return []
    return provider_chain(db, None, get_setting(db, "auto_ai_language") or "en")


def _empty(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def apply(comic: Comic, data: dict, provider_id: str) -> list[str]:
    """Fills the empty, unlocked fields from the AI's answer; returns what it filled."""
    if is_book(comic):
        return apply_book(comic, data, provider_id)
    from .library import locked_fields

    locked = locked_fields(comic)
    try:
        confidence = float(data.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < MIN_CONFIDENCE:
        comic.meta_status = UNSURE
        return []
    filled = []
    for field, key in (("title", "title"), ("year", "year"), ("month", "month"), ("publisher_name", "publisher"),
                       ("summary", "summary")):
        value = data.get(key)
        if _empty(value) or field in locked or not _empty(getattr(comic, field)):
            continue
        setattr(comic, field, value.strip() if isinstance(value, str) else value)
        filled.append(field)
    if "creators" not in locked:
        creators = json.loads(comic.creators_json or "{}")
        for role in ("writer", "artist"):
            names = [n.strip() for n in data.get(role) or [] if isinstance(n, str) and n.strip()][:4]
            if names and not creators.get(role) and not (role == "writer" and creators.get("author")):
                creators[role] = names
                filled.append(role)
        comic.creators_json = json.dumps(creators, ensure_ascii=False)
    if isbn_svc.apply_ai(comic, data.get("isbn")):  # 0.31: only one of the ISBNs found in the file
        filled.append("isbn")
    comic.meta_status = DONE
    comic.meta_source = f"ai:{provider_id}"
    note_web(comic, data, filled)
    return filled


# 0.43: the answer's field -> what ``apply`` reports as filled
WEB_FILLED = {"title": "title", "year": "year", "publisher": "publisher_name", "summary": "summary",
              "writer": "writer", "artist": "artist"}


def note_web(comic: Comic, data: dict, filled: list[str]) -> None:
    """0.43: the fields this fill took from a web search, with the pages it cited, kept with the comic (the
    comic page shows them); a fill that took nothing from the search leaves the note as it was."""
    web = data.get("_web") if isinstance(data, dict) else None
    if not isinstance(web, dict):
        return
    fields = [WEB_FILLED[f] for f in web.get("fields") or [] if f in WEB_FILLED and WEB_FILLED[f] in filled]
    if "writer" in (web.get("fields") or []) and "author" in filled:  # a book's writer is its author
        fields.append("author")
    if fields:
        comic.web_sources_json = json.dumps({"fields": fields, "sources": web.get("sources") or []},
                                            ensure_ascii=False)


# --- books (0.29) ------------------------------------------------------------------------------------------------

BOOK_SHARED = ("title", "year", "month", "publisher_name", "summary", "language", "series_name", "number",
               "number_value", "creators_json")


def _completes(current: str | None, proposed: str | None) -> bool:
    """The AI's title completes one the file name cut short ("..., czyli ogród n" -> "..., czyli ogród na
    dachu"): it starts with the current one and is longer."""
    if not current or not proposed:
        return False
    a, b = current.strip().casefold(), proposed.strip().casefold()
    return len(b) > len(a) and b.startswith(a)


def apply_book(comic: Comic, data: dict, provider_id: str) -> list[str]:
    """A book: fills what is empty and not edited by hand (title, author, series and number, year, publisher,
    language, description, tags); a title cut short by the file name may be completed, a title or authors that only a
    guess of the file name gave (``library.unsure_fields``) are replaced or confirmed. Never overwrites a field the user
    edited (locked). The file name's values were applied by the scan already."""
    from .filename_parser import number_value
    from .language import known, normalize
    from .library import locked_fields, settle, unsure_fields

    locked, guesses = locked_fields(comic), unsure_fields(comic)
    try:
        confidence = float(data.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < MIN_CONFIDENCE:
        comic.meta_status = UNSURE
        return []
    filled: list[str] = []
    from .books import strip_isbn

    from .books import clean_book_title, file_stem, junk_meta_title, slug_like

    title = (data.get("title") or "").strip() if isinstance(data.get("title"), str) else ""
    title = strip_isbn(title)[0]  # an ISBN is never part of a title (0.30)
    title, edition = clean_book_title(title) if title else (title, None)  # no ". eBook. Pdf" tail
    if edition and not comic.edition and "edition" not in locked:  # 0.77: the user's edit stays
        comic.edition = edition
    stem = file_stem(comic.file_name or "")
    # a title that is only the file's shop slug (or junk metadata) is no title: the AI's replaces it
    weak = slug_like(comic.title, stem) or junk_meta_title(comic.title, stem)
    weak = weak or "title" in guesses
    if title == comic.title:
        settle(comic, "title")  # the guess was right
    elif title and "title" not in locked and (_empty(comic.title) or _completes(comic.title, title) or weak):
        defaulted_series = (comic.series_name or "").strip() == (comic.title or "").strip()
        comic.title = title
        filled.append("title")
        if defaulted_series and "series_name" not in locked and not data.get("series"):
            comic.series_name = title  # a book without a series is its own series, named after the title
    for field, key in (("year", "year"), ("month", "month"), ("publisher_name", "publisher"), ("summary", "summary")):
        value = data.get(key)
        if _empty(value) or field in locked or not _empty(getattr(comic, field)):
            continue
        setattr(comic, field, value.strip() if isinstance(value, str) else value)
        filled.append(field)
    lang = normalize(data.get("language")) if data.get("language") else None
    if lang and "language" not in locked and not known(comic):
        comic.language, comic.language_source = lang, "ai"
        filled.append("language")
    series = (data.get("series") or "").strip() if isinstance(data.get("series"), str) else ""
    series = strip_isbn(series)[0]
    series = (clean_book_title(series)[0] or series) if series else series
    # the series only replaces the stand-in (the book's own title) and only when the name gave none
    if series and "series_name" not in locked and (comic.series_name or "").strip() in ("", (comic.title or "").strip()) \
            and series.casefold() != (comic.title or "").casefold():
        from .book_cycles import existing_spelling

        comic.series_name = existing_spelling(comic, series)  # 0.56: an existing cycle's spelling
        filled.append("series")
        number = (data.get("number") or "").strip() if isinstance(data.get("number"), str) else ""
        if number and "number" not in locked and not comic.number:
            comic.number, comic.number_value = number[:32], number_value(number)
            comic.number_kind = "issue"
    if "creators" not in locked:
        creators = json.loads(comic.creators_json or "{}")
        names = [n.strip() for n in data.get("writer") or [] if isinstance(n, str) and n.strip()]
        from sqlalchemy.orm import object_session

        from .book_authors import clean_names
        from .books import people

        session = object_session(comic)  # the one rule for a book's authors
        names = (clean_names(session, names, publisher=comic.publisher_name) if session is not None
                 else people(names, publisher=comic.publisher_name))[:4]
        guess = "creators" in guesses
        if names and guess:
            settle(comic, "creators")
        if names and ((not creators.get("author") and not creators.get("writer"))
                      or (guess and names != creators.get("author"))):
            creators["author"] = names
            comic.creators_json = json.dumps(creators, ensure_ascii=False)
            filled.append("author")
        elif names and creators.get("author"):
            # the same names in another order ("Zorn Adam" -> "Adam Zorn"): the AI, with the book's metadata
            # as evidence, puts the given name first; other authors are never replaced
            def words(name: str) -> list[str]:
                return sorted(name.casefold().split())

            fixed = [next((n for n in names if words(n) == words(a) and n != a), a) for a in creators["author"]]
            if fixed != creators["author"]:
                creators["author"] = fixed
                comic.creators_json = json.dumps(creators, ensure_ascii=False)
                filled.append("author order")
    # 0.53: up to 5 themes from the AI (in the install language; 1.3: as genres), never one the user deleted,
    # nothing removed: applied by the job (book_types.add_ai_tags needs the session)
    if data.get("tags") and "genres" not in locked:
        filled.append("tags")
    # 0.53: the type only from the user's list (``data["book_type"]`` was checked against it: book_types.pick)
    if data.get("book_type") and "book_type" not in locked and not getattr(comic, "book_type", None):
        comic.book_type = data["book_type"]
        filled.append("book_type")
    if isbn_svc.apply_ai(comic, data.get("isbn")):  # 0.31: only one of the ISBNs found in the file
        filled.append("isbn")
    comic.meta_status = DONE
    comic.meta_source = f"ai:{provider_id}"
    note_web(comic, data, filled)
    return filled


def share_with_formats(db: Session, book: Comic) -> list[Comic]:
    """All formats of one book share the AI's result: its other formats get the book's values where theirs
    are EMPTY and the user did not lock them (0.46: a value of their own is never overwritten; a series that
    is only the stand-in, the format's own title, counts as empty, and a title the file name cut short may be
    completed, like in ``apply_book``; a guess gives way to a name that is none), and the book's status when something
    was filled or they were still waiting. Attachments keep their own (never asked). Returns them."""
    from ..models import ROLE_FORMAT
    from .language import known
    from .library import locked_fields, mark_unsure, unsure_fields

    out = []
    guessed = unsure_fields(book)
    for other in db.scalars(select(Comic).where(Comic.book_id == book.id, Comic.file_role == ROLE_FORMAT,
                                                Comic.trashed.is_(False))):
        locked = locked_fields(other)
        filled = False
        stand_in = (other.series_name or "").strip() in ("", (other.title or "").strip())  # before the title moves
        for field in BOOK_SHARED:
            if field == "number_value":
                continue  # travels with the number
            key = "creators" if field == "creators_json" else field
            value = getattr(book, field) if field != "language" or known(book) else None
            if field == "title":  # like apply_book: a title the file name cut short may be completed
                may = _empty(other.title) or _completes(other.title, value)
            else:
                may = stand_in if field == "series_name" else _open(other, field)
            may = may or (key in unsure_fields(other) and key not in guessed)
            if key in locked or _blank(value) or not may:
                continue
            setattr(other, field, value)
            if key in guessed:
                mark_unsure(other, unsure_fields(other) | {key})
            if field == "number":
                other.number_value = book.number_value
            elif field == "language":
                other.language_source = book.language_source
            filled = True
        if filled or other.meta_status in (BOOK_WAIT, "pending", "unmatched", None):
            other.meta_status, other.meta_source = book.meta_status, book.meta_source
        out.append(other)
    return out


def _blank(value) -> bool:
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            return not any(json.loads(value).values())  # creators_json "{}" or only empty roles
        except (ValueError, AttributeError):
            return False
    return _empty(value)


def _open(other: Comic, field: str) -> bool:
    """May ``share_with_formats`` write this field of another format: it is empty (a language: not known)."""
    from .language import known

    if field == "language":
        return not known(other)
    current = getattr(other, field)
    if field == "creators_json":
        return _blank(current or "{}")
    return _empty(current)


def note_unavailable(seconds: float | None = None) -> None:
    """0.45: no provider can answer: the automatic fill (``jobs._follow_up``) waits ``UNAVAILABLE_BACKOFF``."""
    import time

    global _unavailable_until
    _unavailable_until = time.monotonic() + (UNAVAILABLE_BACKOFF if seconds is None else seconds)


def backing_off() -> bool:
    import time

    return time.monotonic() < _unavailable_until
