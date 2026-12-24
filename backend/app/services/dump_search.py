"""0.46: search and quick filters in the Dump.

The Dump page's search box looks through the file name, the proposed series, the publisher and the title of every
listed file, case and diacritics ignored ("zolc" finds "Żółć"), and each word also against the fields with spaces
and punctuation removed ("spiderman" finds "Spider-Man"); the quick filters narrow it to files without a
publisher, files without a proposal, frames already in the library (the series they join, or a copy / duplicate of a
file) and one language. The answer is whole frames, paged like the full list.

Everything works on the ``dump_cache`` snapshot the list is served from: its ids, order and groups. A search never
groups the Dump again. What it needs on top is kept with the snapshot (``Snapshot._search``), so it is made once per
snapshot (a new snapshot is a new object: any change of the Dump makes one):

* ``Index``: one folded text per listed file and its flags (no publisher, no proposal, language), from two
  column-only queries over the listed ids (no ORM rows), the stored edits waiting for the Dump included;
* the "series already in the library" frames, from ``Snapshot.existing_series`` (the same answer the page shows,
  kept with the snapshot), asked only for files whose library holds a series of their name or that have a
  ComicVine volume;
* the "copy in the library" files (``organizer.library_matches``, ``replace.replacement_candidate``, a pending
  duplicate group), which depend on hashes the background jobs fill in without making a new snapshot: kept under
  a stamp of those tables as well;
* the results of the last few queries (``RESULTS``).
"""

from __future__ import annotations

import re
import threading
import unicodedata
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Comic, ComicHash, DuplicateGroup, DuplicateMember, OrganizeItem

MAX_QUERY = 200  # characters of the search text that count
RESULTS = 16  # query results kept per snapshot
IN_LIBRARY = ("series", "copy")  # in_library=series: the frame joins a library series; copy: a copy / duplicate
UNKNOWN = "none"  # lang=none: files whose language is not known

# letters NFKD does not take apart (the same table as services/authors.py)
_FOLD = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i", "þ": "th"})
_NOT_WORD = re.compile(r"[\W_]+")
_lock = threading.Lock()


def fold(text: str | None) -> str:
    """Lower case, no diacritics, punctuation as spaces: "Żółć: Spider-Man" -> "zolc spider man"."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text.casefold().translate(_FOLD))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(_NOT_WORD.sub(" ", text).split())


@dataclass(frozen=True)
class Query:
    words: tuple[str, ...] = ()
    no_publisher: bool = False
    no_proposal: bool = False
    in_library: str = ""  # "" | "series" | "copy"
    lang: str | None = None  # None: any; "none": unknown; else a language code

    @property
    def active(self) -> bool:
        return bool(self.words or self.no_publisher or self.no_proposal or self.in_library or self.lang is not None)

    def key(self) -> tuple:
        return (self.words, self.no_publisher, self.no_proposal, self.in_library, self.lang)


def parse(q: str | None = None, no_publisher: bool = False, no_proposal: bool = False, in_library: str | None = None,
          lang: str | None = None) -> Query:
    """The request's parameters as a ``Query`` (unknown values are ignored, not refused: a stale link still works)."""
    words = tuple(dict.fromkeys(fold((q or "")[:MAX_QUERY]).split()))
    lang = (lang or "").strip().lower()[:16] or None
    return Query(words=words, no_publisher=bool(no_publisher), no_proposal=bool(no_proposal),
                 in_library=in_library if in_library in IN_LIBRARY else "", lang=lang)


@dataclass
class Index:
    text: dict[int, str]  # comic id -> folded file name, series, publisher and title
    no_publisher: frozenset[int]
    no_proposal: frozenset[int]  # no proposal yet ("analysing"), or one without a destination
    lang: dict[int, str]  # comic id -> language code ("" = unknown)
    # 0.46: the same fields without spaces ("spider man" -> "spiderman"), one per field ("|" between): the query word
    # "spiderman" finds "Spider-Man" and "Spider Man", never a word across two fields
    compact: dict[int, str] = field(default_factory=dict)
    results: dict[tuple, list[int]] = field(default_factory=dict)
    joins: frozenset[str] | None = None  # frames (group keys) that join a series of the library
    copies: tuple[tuple, frozenset[int]] | None = None  # (stamp, comic ids with a library copy or a duplicate)


def _chunks(values, size: int = 500):
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


def _store(snap) -> dict:
    store = getattr(snap, "_search", None)
    if store is None:  # a snapshot made without the field (tests build them by hand)
        store = {}
        snap._search = store
    return store


def build_index(db: Session, snap) -> Index:
    """The search data of every file ``snap`` lists, from the database as it is now (column queries only)."""
    from .dump_actions import pending_edits

    ids = list(snap.ids)
    comics: dict[int, tuple] = {}
    items: dict[int, tuple] = {}
    for chunk in _chunks(ids):
        for row in db.execute(select(Comic.id, Comic.file_name, Comic.series_name, Comic.publisher_name, Comic.title,
                                     Comic.language).where(Comic.id.in_(chunk))):
            comics[row[0]] = row
        for row in db.execute(select(OrganizeItem.comic_id, OrganizeItem.id, OrganizeItem.series,
                                     OrganizeItem.publisher, OrganizeItem.title, OrganizeItem.dest_path)
                              .where(OrganizeItem.comic_id.in_(chunk))):
            items[row[0]] = row
    waiting = pending_edits(db)  # edits stored while a job held the Dump: searched as the page shows them
    text: dict[int, str] = {}
    compact: dict[int, str] = {}
    no_publisher: set[int] = set()
    no_proposal: set[int] = set()
    lang: dict[int, str] = {}
    for cid in ids:
        comic = comics.get(cid)
        if comic is None:
            continue
        _id, file_name, series, publisher, title, language = comic
        item = items.get(cid)
        if item is None:
            no_proposal.add(cid)
        else:
            _cid, item_id, series, publisher, title, dest = item
            changes = waiting.get(item_id) or {}
            series = changes.get("series", series)
            publisher = changes.get("publisher", publisher)
            title = changes.get("title", title)
            if not dest:
                no_proposal.add(cid)
        if not (publisher or "").strip():
            no_publisher.add(cid)
        folded = [fold(v) for v in (file_name, series, publisher, title) if v]
        text[cid] = " | ".join(folded)
        compact[cid] = "|".join(f.replace(" ", "") for f in folded)
        lang[cid] = (language or "").lower()
    return Index(text=text, no_publisher=frozenset(no_publisher), no_proposal=frozenset(no_proposal), lang=lang,
                 compact=compact)


def index_for(db: Session, snap) -> Index:
    store = _store(snap)
    index = store.get("index")
    if index is None:
        index = build_index(db, snap)
        with _lock:
            index = store.setdefault("index", index)
    return index


def languages(db: Session, snap) -> list[dict]:
    """The languages of the listed files with their counts ("" = unknown), most files first: the filter's choices.
    Kept with the snapshot; one grouped query over the listed ids."""
    store = _store(snap)
    found = store.get("languages")
    if found is None:
        counts: dict[str, int] = {}
        for chunk in _chunks(snap.ids):
            code = func.lower(func.coalesce(Comic.language, ""))
            for language, n in db.execute(select(code, func.count(Comic.id)).where(Comic.id.in_(chunk))
                                          .group_by(code)):
                counts[language or ""] = counts.get(language or "", 0) + n
        found = [{"code": code, "files": n} for code, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
        store["languages"] = found
    return found


def _frame(snap, cid: int) -> str:
    return snap.groups.get(cid) or f"comic|{cid}"


def _joins(db: Session, snap, index: Index) -> frozenset[str]:
    """Frames whose files join a series already in the library ("This collection is already in the library"):
    ``Snapshot.existing_series`` of a member, asked only where the target library holds a series of that name (or merged
    one) or the file has a ComicVine volume (``existing_series`` answers None otherwise, without a query)."""
    if index.joins is not None:
        return index.joins
    from .filename_parser import series_key
    from .merged_names import names as merged_names
    from .organizer import grouping_pass

    rows: dict[int, tuple] = {}
    for chunk in _chunks(snap.ids):
        for row in db.execute(select(OrganizeItem.comic_id, OrganizeItem.library_id, OrganizeItem.series,
                                     Comic.cv_volume_id).join(Comic, Comic.id == OrganizeItem.comic_id)
                              .where(OrganizeItem.comic_id.in_(chunk))):
            rows[row[0]] = row
    from ..models import Library, Series

    shelves = set(db.scalars(select(Library.id).where(Library.is_dump.is_(False))))
    names = {(lib, (key or "").split("@", 1)[0]) for lib, key in db.execute(select(Series.library_id, Series.key))
             if lib in shelves} | {n for n in merged_names(db) if n[0] in shelves}
    found: set[str] = set()
    with Session(bind=db.get_bind()) as own, grouping_pass(own):  # rows loaded here stay out of the request's session
        for cid in snap.ids:
            frame = _frame(snap, cid)
            row = rows.get(cid)
            if frame in found or row is None:
                continue
            _cid, library_id, series, cv_volume = row
            if not library_id or not (series or "").strip():
                continue
            if (library_id, series_key(series)) not in names and not cv_volume:
                continue
            item = own.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == cid))
            comic = own.get(Comic, cid)
            if item is not None and comic is not None and snap.existing_series(own, item, comic) is not None:
                found.add(frame)
        own.rollback()
    index.joins = frozenset(found)
    return index.joins


def copies_stamp(db: Session) -> tuple:
    """What the "copy in the library" answer reads besides the snapshot: hashes (comics' newest change, the hash
    history) and the pending duplicate groups."""
    return (
        str(db.scalar(select(func.max(Comic.updated_at)))),
        db.scalar(select(func.max(ComicHash.id))),
        tuple(db.execute(select(func.count(DuplicateGroup.id), func.max(DuplicateGroup.id))
                         .where(DuplicateGroup.status == "pending")).one()),
    )


def _copies(db: Session, snap, index: Index, stamp: tuple) -> frozenset[int]:
    """Listed files that are already in the library: the same file / pages (``library_matches``, the page's red box),
    the same issue (``replacement_candidate``) or a member of a pending duplicate group."""
    if index.copies is not None and index.copies[0] == stamp:
        return index.copies[1]
    from . import dump_cache
    from .organizer import library_matches
    from .replace import replacement_candidate, replacement_index

    found: set[int] = set()
    replacements = replacement_index(db, dump_cache.state_key())
    with Session(bind=db.get_bind()) as own:  # 8000 rows are not kept in the request's session
        for chunk in _chunks(snap.ids):
            comics = [c for c in own.scalars(select(Comic).where(Comic.id.in_(chunk))) if not c.missing]
            matches = library_matches(own, [c for c in comics if c.full_hash or c.content_hash])
            found |= {cid for cid, match in matches.items() if match is not None}
            items = {it.comic_id: it for it in own.scalars(select(OrganizeItem).where(
                OrganizeItem.comic_id.in_([c.id for c in comics if c.number_value is not None])))}
            # 0.64: the same issue of the same run only (``replace.run_verdict``), as the card's Replace
            found |= {c.id for c in comics if c.id not in found and c.number_value is not None
                      and replacement_candidate(own, c, replacements, item=items.get(c.id),
                                                group=snap.groups.get(c.id)) is not None}
            found |= set(own.scalars(select(DuplicateMember.comic_id)
                                     .join(DuplicateGroup, DuplicateGroup.id == DuplicateMember.group_id)
                                     .where(DuplicateGroup.status == "pending", DuplicateMember.comic_id.in_(chunk))))
            own.expunge_all()
        own.rollback()
    index.copies = (stamp, frozenset(found))
    return index.copies[1]


def search(db: Session, snap, query: Query) -> list[int]:
    """The listed ids of the frames that match ``query``, in list order (whole frames: a frame matches when one of
    its files matches the text and every file filter, and the frame filter holds)."""
    index = index_for(db, snap)
    stamp = copies_stamp(db) if query.in_library == "copy" else None
    key = (query.key(), stamp)
    hit = index.results.get(key)
    if hit is not None:
        return hit
    joins = _joins(db, snap, index) if query.in_library == "series" else None
    copies = _copies(db, snap, index, stamp) if query.in_library == "copy" else None
    want_lang = None if query.lang is None else ("" if query.lang == UNKNOWN else query.lang)
    matched: set[str] = set()
    for cid in snap.ids:
        frame = _frame(snap, cid)
        if frame in matched:
            continue
        text = index.text.get(cid)
        if text is None:
            continue
        if query.words and not all(w in text or w in index.compact.get(cid, "") for w in query.words):
            continue
        if query.no_publisher and cid not in index.no_publisher:
            continue
        if query.no_proposal and cid not in index.no_proposal:
            continue
        if want_lang is not None and index.lang.get(cid, "") != want_lang:
            continue
        if joins is not None and frame not in joins:
            continue
        if copies is not None and cid not in copies:
            continue
        matched.add(frame)
    out = [cid for cid in snap.ids if _frame(snap, cid) in matched]
    with _lock:
        if len(index.results) >= RESULTS:
            index.results.pop(next(iter(index.results)))
        index.results[key] = out
    return out
