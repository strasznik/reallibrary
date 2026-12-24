"""0.56 (books part 1: order in authors): authors of books as entities.

One ``Author`` per person, whatever the books write: "Andrzej Sapkowski", "Sapkowski, Andrzej", "SAPKOWSKI Andrzej"
and "Andrzej Sapkówski" share one name key (``authors.author_key``: folded words in sorted order) and are one author
at once. Every spelling seen is an ``AuthorAlias`` (key -> author). A book's own row in a Books library is linked to
its authors (``BookAuthor``) from ``Comic.creators_json`` (roles "author", else "writer").

Matching a spelling whose key is new (``resolve``): deterministic only.
* An initials spelling ("A. Sapkowski", "Sapkowski A.") joins the ONE author it can be: the same full words, each
  initial matches a given name ("Andrzej"), and the family name (the last word) is the same. Another family name ("S.
  Andrzej"), two possible people ("Andrzej Sapkowski" and "Anna Sapkowski"), or a surname alone ("Sapkowski"): never
  joined automatically; the spelling is an author of its own and the pair goes to the user's list "Authors to merge"
  (``merge_proposals``: one click per row, Undo; the same pattern as 0.52's "Tidy series names"). The user's
  "Different people" (``AuthorPair``) keeps two spellings apart for good.
* Merges are the user's and permanent: only the user's Undo or "Separate this spelling" takes
  them apart; no automatic path moves an alias that a merge or the user set.

Links are made again from the book's names whenever they may have changed: ``Comic.authors_dirty`` (set by the
attribute events in models.py) -> ``sync`` (startup, the scheduler every minute, the author pages, the user's
edits). Database only, no file access.

For other parts (ISBN metadata): ``set_book_authors(db, book, names, source)`` writes a book's authors as a
non-user, unlocked value (only when the book has none and the user did not lock them) and links them.
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from datetime import UTC, datetime

from sqlalchemy import delete, func, insert, or_, select, update
from sqlalchemy.orm import Session

from ..models import (
    KIND_BOOK,
    Author,
    AuthorAlias,
    AuthorMerge,
    AuthorPair,
    BookAuthor,
    Comic,
    Library,
    Publisher,
)
from . import person_names
from .authors import SUFFIXES, author_key, name_words

log = logging.getLogger(__name__)

ROLES = ("author", "writer")  # a book's people: "author" (writer when a ComicInfo of a CBZ book says so)
AUTO, MERGE, OWNER = "auto", "merge", "owner"
SAME, INITIALS, SURNAME = "same", "initials", "surname"
NOT_FOUND = "Author not found"
SYNC_BATCH = 500


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# --- normalisation ------------------------------------------------------------------------------------------------

def split_names(text: str | None) -> list[str]:
    """Names typed in one field (the user's Dump Author field): "," or ";" between people ("Andrzej Sapkowski, Neil
    Gaiman"), "Sapkowski, Andrzej" is one person turned round ("Andrzej Sapkowski"), the one rule of
    ``books.people`` (``typed``: nobody dropped). Empty parts go, the order is kept, duplicates (by key) go."""
    from .books import people

    return people([text or ""], typed=True)


def join_names(names: list[str]) -> str:
    """People in one field, as the user reads and types them: ", " between them; "; " only when ", " would read back
    as other people ("Zorn, Brandt" is "Brandt Zorn" when typed)."""
    names = [n for n in names or [] if n]
    joined = ", ".join(names)
    if [author_key(n) for n in split_names(joined)] == [author_key(n) for n in names]:
        return joined
    return "; ".join(names)


def _publisher_keys(db: Session) -> set[str]:
    return {k for k in (author_key(n) for n in db.scalars(select(Publisher.name))) if k}


class KnownPeople:
    """The people the library knows as authors, as a container of ``authors.author_key``: an author of a book other than
    ``but`` (a book is no evidence for its own reading) whose authors are no guess, or one the user decided about. Asked
    key by key and remembered, so a scan of one file does not load every author."""

    def __init__(self, db: Session, but: int | None = None):
        self._db, self._but, self._found = db, but, {}

    def __contains__(self, key: str) -> bool:
        if not key:
            return False
        if key not in self._found:
            books = select(BookAuthor.author_id).join(Comic, Comic.id == BookAuthor.comic_id).where(
                BookAuthor.author_id == Author.id, BookAuthor.comic_id != (self._but or 0),
                func.coalesce(Comic.unsure_fields_json, "").not_like('%"creators"%'))
            self._found[key] = self._db.scalar(
                select(AuthorAlias.id).join(Author, Author.id == AuthorAlias.author_id)
                .where(AuthorAlias.key == key, or_(AuthorAlias.source != AUTO, Author.name_locked.is_(True),
                                                   books.exists()))) is not None
        return self._found[key]


def entity_spelling(db: Session, name: str, catalogue: bool = False) -> str:
    """A name as the library writes the person, when only the word order differs: the author entity's name ("Nowak
    Jan" of a file name -> "Jan Nowak"), itself given name first where the words say so (``person_names``: the first
    spelling seen does not decide for every later book); ``catalogue`` (it came in a catalogue's capitals, "NOWAK
    JAN", family name first by custom): else the order other books store (a person only the Dump has). A name
    nobody writes otherwise is never turned round blindly."""
    if len(name.split()) < 2:
        return name
    key = author_key(name)
    alias = db.scalar(select(AuthorAlias).where(AuthorAlias.key == key)) if key else None
    author = db.get(Author, alias.author_id) if alias is not None else None
    if author is not None:
        known = author.name if author.name_locked else person_names.given_first(author.name)
        if known == name or author_key(known) != key or name_words(known) == name_words(name):
            return name
        if not author.name_locked and person_names.is_initial(known.split()[0]) and person_names.is_given(name.split()[0]):
            return name  # "Adam Z.": the given name is written out, no reason for "Z. Adam"
        return known
    return (_stored_order(db, name, key) if catalogue else None) or name


def _stored_order(db: Session, name: str, key: str) -> str | None:
    """The other word order of a two-word name as books store it (proper case), the most frequent one."""
    from sqlalchemy import and_

    words = name.split()
    if len(words) != 2 or not key:
        return None
    mine = name_words(name)
    own, others = 0, Counter()
    rows = db.scalars(select(Comic.creators_json).where(Comic.format == "book", and_(
        *[Comic.creators_json.like(f"%{w.replace('%', '').replace('_', '')}%") for w in words])).limit(500))
    for raw in rows:
        try:
            creators = json.loads(raw or "{}")
        except ValueError:
            continue
        for n in (creators.get("author") or creators.get("writer") or []) if isinstance(creators, dict) else []:
            if not isinstance(n, str) or "," in n or author_key(n) != key:
                continue
            if name_words(n) == mine:
                own += 1
            elif _proper_case(n):
                others[" ".join(n.split())] += 1
    if not others:
        return None
    best, count = others.most_common(1)[0]
    return best if count >= own else None


def clean_names(db: Session, names: list[str] | None, *, publisher: str | None = None, hint: str | None = None,
                typed: bool = False) -> list[str]:
    """The one rule for a book's authors (``books.people``) plus what the library knows: the
    known publishers (dropped from an author list next to a person) and the author entities' word order
    (``entity_spelling``). Every place that reads a book's authors writes them through this."""
    from .books import people

    raw = [n for n in names or [] if isinstance(n, str) and n.strip()]
    several = len(raw) > 1 or any(c in n for n in raw for c in ",;&/")
    publishers = _publisher_keys(db) if several and not typed else None
    caps = {author_key(n) for n in raw if not _proper_case(n)}
    caps |= {author_key(w) for w in _caps_runs(hint)}
    return [entity_spelling(db, n, catalogue=author_key(n) in caps)
            for n in people(raw, publisher=publisher, hint=hint, publishers=publishers, typed=typed,
                            known=KnownPeople(db))]


def _caps_runs(text: str | None) -> list[str]:
    """Runs of 2+ words in capitals in a file name or title ("Zq Title - NOWAK JAN")."""
    import re

    return [m.group(0) for m in re.finditer(r"\b[^\W\d_]{2,}(?:\s+[^\W\d_]{2,})+\b", text or "")
            if m.group(0).isupper()]


def _parts(name: str) -> tuple[set[str], list[str]]:
    """(full words of 2+ letters, single-letter initials) of a name, folded ("J.R.R. Tolkien" -> {tolkien}, [j,r,r])."""
    words = name_words(name)
    return {w for w in words if len(w) >= 2}, [w for w in words if len(w) == 1]


def compat(a: str, b: str) -> str | None:
    """Can two spellings be one person? ``SAME`` (one key), ``INITIALS`` (same full words, the initials of one
    match given names of the other: "A. Sapkowski" ~ "Andrzej Sapkowski", "J. R. R. Tolkien" ~ "John Ronald Reuel
    Tolkien"), ``SURNAME`` (one name is a part of the other without initials: "Sapkowski" ~ "Andrzej Sapkowski":
    weak), None (another person: "Anna Sapkowski" vs "Andrzej Sapkowski", "J. Smith" vs "K. Smith")."""
    if not a or not b:
        return None
    if author_key(a) == author_key(b):
        return SAME
    full_a, init_a = _parts(a)
    full_b, init_b = _parts(b)
    shared = full_a & full_b
    if not shared:
        return None
    rest_a, rest_b = full_a - shared, full_b - shared
    if rest_a and rest_b:
        return None  # two different given names (or surnames)
    if rest_a or (not rest_b and len(init_a) > len(init_b)):
        (rest_a, init_a), (rest_b, init_b) = (rest_b, init_b), (rest_a, init_a)
    # now ``a`` is the poorer one: its full words are all in ``b``
    pool = sorted(rest_b) + list(init_b)
    for letter in init_a:
        hit = next((w for w in pool if w[0] == letter), None)
        if hit is None:
            return None
        pool.remove(hit)
    if not init_a:
        return SURNAME if rest_b else None
    return INITIALS


def _family_name(spelling: str) -> str:
    """The last word of a name as it is shown, folded, without "Jr." and the like."""
    return next((w for w in reversed(name_words(display_form(spelling))) if w not in SUFFIXES), "")


def display_form(spelling: str) -> str:
    """How a spelling reads as a display name: "Sapkowski, Andrzej" -> "Andrzej Sapkowski", "Sapkowski A." -> "A.
    Sapkowski", "Sapkowski Andrzej J." -> "Andrzej J. Sapkowski" ("Adam Z." stays). Other words without a comma are not
    turned round here: which of two words is the given name is read by ``books.people``."""
    name = " ".join((spelling or "").split())
    if name.count(",") == 1:
        last, first = (p.strip() for p in name.split(","))
        if last and first:
            return f"{first} {last}"
    return person_names.initials_first(name)


def _rule_form(spelling: str) -> str:
    """A spelling read with the one rule when it is one person ("dr Jan Nowak" -> "Jan Nowak",
    "Scholastic (COR)" -> "Scholastic"): an old spelling merged into an author never becomes its name again."""
    from .books import people

    names = people([spelling])
    return names[0] if len(names) == 1 else spelling


def _proper_case(spelling: str) -> bool:
    """No word written all in capitals ("SAPKOWSKI Andrzej" is a catalogue's spelling, not a display name); initials
    are no word ("J.R.R.")."""
    return not any(len(w) > 2 and w.isupper() and "." not in w for w in spelling.replace(",", " ").split())


def _rank(spelling: str, count: int) -> tuple:
    full, initials = _parts(spelling)
    return (len(full), -len(initials), _proper_case(spelling), count, "," not in spelling, spelling)


# --- links ----------------------------------------------------------------------------------------------------------

def book_names(comic: Comic) -> list[str]:
    try:
        creators = json.loads(comic.creators_json or "{}")
    except ValueError:
        return []
    if not isinstance(creators, dict):
        return []
    names = creators.get("author") or creators.get("writer") or []
    out, seen = [], set()
    for n in names if isinstance(names, list) else []:
        if isinstance(n, str) and n.strip() and (k := author_key(n)) and k not in seen:
            seen.add(k)
            out.append(" ".join(n.split())[:255])
    return out


def _book_libraries(db: Session) -> list[int]:
    return list(db.scalars(select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False))))


def links_book(comic: Comic, book_libs: set[int]) -> bool:
    """A row that has author links: a book's own row (not a format or attachment) in a Books library, present."""
    return (comic.library_id in book_libs and comic.book_id is None and comic.format == "book"
            and comic.file_role != "attachment" and not comic.missing and not comic.trashed)


def _apart(db: Session, key: str, keys: list[str]) -> bool:
    if not keys:
        return False
    pairs = [tuple(sorted((key, k))) for k in keys if k != key]
    if not pairs:
        return False
    rows = db.execute(select(AuthorPair.key_a, AuthorPair.key_b).where(
        AuthorPair.key_a.in_({a for a, _ in pairs}), AuthorPair.key_b.in_({b for _, b in pairs}))).all()
    return bool(set(map(tuple, rows)) & set(pairs))


def candidates(db: Session, spelling: str) -> list[tuple[Author, str]]:
    """Authors this (new) spelling can be, with how sure: every alias must allow it (``compat`` not None) and none
    may be kept apart from it by the user. Database only: aliases sharing a full word of the spelling."""
    full, _ = _parts(spelling)
    if not full:
        return []
    key = author_key(spelling)
    rows = _aliases_with_words(db, full)
    by_author: dict[int, list[AuthorAlias]] = defaultdict(list)
    for alias in rows:
        by_author[alias.author_id].append(alias)
    out = []
    for author_id, aliases in by_author.items():
        # every alias of the author, not only those sharing a word: "Anna Sapkowski" is not an author holding
        # "A. Sapkowski" and "Andrzej Sapkowski"
        every = list(db.scalars(select(AuthorAlias).where(AuthorAlias.author_id == author_id)))
        kinds = [compat(spelling, a.spelling) for a in every]
        if not kinds or None in kinds or _apart(db, key, [a.key for a in every]):
            continue
        author = db.get(Author, author_id)
        if author is None:
            continue
        kind = SAME if SAME in kinds else INITIALS if INITIALS in kinds else SURNAME
        out.append((author, kind))
    return out


def _aliases_with_words(db: Session, words: set[str]) -> list[AuthorAlias]:
    """Aliases whose key holds one of these words (keys are space-separated folded words)."""
    conds = []
    for w in words:
        conds += [AuthorAlias.key == w, AuthorAlias.key.like(f"{w} %"), AuthorAlias.key.like(f"% {w}"),
                  AuthorAlias.key.like(f"% {w} %")]
    return list(db.scalars(select(AuthorAlias).where(or_(*conds)))) if conds else []


def resolve(db: Session, spelling: str) -> Author | None:
    """The author of a spelling: its alias; else the one author an initials spelling can be, with the same family name
    (alias "auto"); else a new author. None for a name without words."""
    key = author_key(spelling)
    if not key:
        return None
    alias = db.scalar(select(AuthorAlias).where(AuthorAlias.key == key))
    if alias is not None:
        return db.get(Author, alias.author_id)
    found = [(a, k) for a, k in candidates(db, spelling) if k in (SAME, INITIALS)]
    author = found[0][0] if len(found) == 1 else None
    if author is not None and _family_name(spelling) not in {_family_name(s) for s in db.scalars(
            select(AuthorAlias.spelling).where(AuthorAlias.author_id == author.id))}:
        author = None
    if author is None:  # nobody, or two possible people: an author of its own (the merge list shows the pair)
        author = Author(name=display_form(spelling)[:255])
        db.add(author)
        db.flush()
    db.add(AuthorAlias(author_id=author.id, key=key, spelling=spelling[:255], source=AUTO))
    db.flush()
    return author


def link(db: Session, comic: Comic, book_libs: set[int] | None = None) -> list[int]:
    """(Re)makes one book's links from its names; returns the author ids. A row that links nothing loses its links."""
    book_libs = set(_book_libraries(db)) if book_libs is None else book_libs
    wanted: list[tuple[int, str]] = []
    if links_book(comic, book_libs):
        for name in book_names(comic):
            author = resolve(db, name)
            if author is not None and author.id not in [a for a, _ in wanted]:
                wanted.append((author.id, name))
    current = {r.author_id: r for r in db.scalars(select(BookAuthor).where(BookAuthor.comic_id == comic.id))}
    keep = {a for a, _ in wanted}
    for author_id, row in current.items():
        if author_id not in keep:
            db.delete(row)
    for pos, (author_id, name) in enumerate(wanted):
        row = current.get(author_id)
        if row is None:
            db.add(BookAuthor(comic_id=comic.id, author_id=author_id, position=pos, spelling=name))
        elif row.position != pos or row.spelling != name:
            row.position, row.spelling = pos, name
    if comic.authors_dirty:
        comic.authors_dirty = False
    db.flush()
    touched = keep | set(current)
    refresh_names(db, touched)
    return [a for a, _ in wanted]


def sync(db: Session, limit: int | None = None) -> int:
    """Links every book marked ``authors_dirty`` (in batches of SYNC_BATCH, committed by the caller) and removes
    authors nobody needs (no book, never touched by the user, no bio). Returns how many rows were linked."""
    ids = list(db.scalars(select(Comic.id).where(Comic.authors_dirty.is_(True)).order_by(Comic.id)
                          .limit(limit or SYNC_BATCH)))
    if not ids:
        return 0
    book_libs = set(_book_libraries(db))
    for cid in ids:
        comic = db.get(Comic, cid)
        if comic is not None:
            link(db, comic, book_libs)
    prune(db)
    db.flush()
    return len(ids)


def sync_all(db: Session) -> int:
    """``sync`` until nothing is marked (committing each batch)."""
    total = 0
    while (n := sync(db)):
        db.commit()
        total += n
    return total


def prune(db: Session) -> int:
    """Authors without books that nobody decided about (no name a user gave, no bio, no merge alias) go."""
    used = select(BookAuthor.author_id).distinct()
    decided = select(AuthorAlias.author_id).where(AuthorAlias.source != AUTO).distinct()
    merged = select(AuthorMerge.target_id).where(AuthorMerge.undone_at.is_(None))
    ids = list(db.scalars(select(Author.id).where(
        Author.id.not_in(used), Author.id.not_in(decided), Author.id.not_in(merged), Author.name_locked.is_(False),
        Author.bio.is_(None))))
    if ids:
        db.execute(delete(AuthorAlias).where(AuthorAlias.author_id.in_(ids)))
        db.execute(delete(Author).where(Author.id.in_(ids)))
    return len(ids)


def refresh_names(db: Session, author_ids) -> None:
    """The display name of authors the user did not name: the fullest spelling ("Andrzej Sapkowski" over "A.
    Sapkowski"), then the one most books use, read given name first; a spelling the user typed in a book keeps its
    word order. A spelling that names several people is no author's name while there is another one."""
    from .books import people

    for author_id in author_ids:
        author = db.get(Author, author_id)
        if author is None or author.name_locked:
            continue
        counts = Counter(dict(db.execute(select(BookAuthor.spelling, func.count()).where(
            BookAuthor.author_id == author_id).group_by(BookAuthor.spelling)).all()))
        for spelling in db.scalars(select(AuthorAlias.spelling).where(AuthorAlias.author_id == author_id)):
            counts.setdefault(spelling, 0)
        if not counts:
            continue
        counts = Counter({s: n for s, n in counts.items() if len(people([s])) < 2}) or counts
        typed = set(db.scalars(select(BookAuthor.spelling).join(Comic, Comic.id == BookAuthor.comic_id).where(
            BookAuthor.author_id == author_id, Comic.locked_fields_json.like('%"creators"%'))))
        forms: Counter = Counter()  # "Sapkowski, Andrzej" and "Andrzej Sapkowski" count as one display form
        for spelling, n in counts.items():
            forms[display_form(spelling if spelling in typed else _rule_form(spelling))] += n
        # a tie keeps the current name (never "Harris Thomas" over "Thomas Harris" by the alphabet)
        name = max(forms, key=lambda s: (*_rank(s, forms[s])[:-1], s == author.name, s))[:255]
        if author.name != name:
            author.name = name


def mark_books(db: Session, author_ids) -> None:
    """The books of these authors are linked again (after an alias moved)."""
    ids = list(db.scalars(select(BookAuthor.comic_id).where(BookAuthor.author_id.in_(list(author_ids)))))
    for comic in db.scalars(select(Comic).where(Comic.id.in_(ids))) if ids else []:
        comic.authors_dirty = True


def relink_spellings(db: Session, author_id: int, keys: set[str]) -> None:
    """This author's books that name one of these keys are linked again (the alias moved to another author)."""
    if not keys:
        return
    for comic in db.scalars(select(Comic).join(BookAuthor, BookAuthor.comic_id == Comic.id)
                            .where(BookAuthor.author_id == author_id)).all():
        if any(author_key(n) in keys for n in book_names(comic)):
            comic.authors_dirty = True
    db.flush()


def rekey(conn) -> int:
    """The stored keys (``AuthorAlias``, ``AuthorPair``) as ``author_key`` makes them now; a no-op when they are.
    Migration, on a connection. Two spellings that share a key now ("J.R.R. Zorn", "JRR Zorn") are one author: the one
    the user decided about, then the one with more books, then the older one stays; an author left without a spelling
    goes with its biography, the user's name and the merges into it handed over. The books of authors joined so are
    linked again (``Comic.authors_dirty``). Returns how many keys changed."""
    aliases, books = AuthorAlias.__table__, dict(conn.execute(
        select(BookAuthor.author_id, func.count()).group_by(BookAuthor.author_id)).all())
    rows = conn.execute(select(aliases.c.id, aliases.c.author_id, aliases.c.key, aliases.c.spelling, aliases.c.source)
                        .order_by(aliases.c.id)).all()
    now = {r.key: author_key(r.spelling) or r.key for r in rows}
    moved = _rekey_pairs(conn, now)
    if all(old == new for old, new in now.items()):
        return moved
    by_key: dict[str, list] = defaultdict(list)
    for r in rows:
        by_key[now[r.key]].append(r)
    left, touched = Counter(r.author_id for r in rows), set()
    into: dict[int, int] = {}  # an author without a spelling -> the one that has it now
    changed = []
    for key, same in by_key.items():
        keep = max(same, key=lambda r: (r.source != AUTO, books.get(r.author_id, 0), -r.id))
        if len(same) == 1 and keep.key == key:
            continue
        if len(same) > 1:
            touched |= {r.author_id for r in same}
        for r in same:
            if r is not keep:
                conn.execute(delete(aliases).where(aliases.c.id == r.id))
                left[r.author_id] -= 1
                if not left[r.author_id]:
                    into[r.author_id] = keep.author_id
        if keep.key != key:
            conn.execute(update(aliases).where(aliases.c.id == keep.id).values(key=f"\x00{keep.id}"))
            changed.append((keep.id, key))
    for alias_id, key in changed:  # after every old key is gone: one row's new key may be another one's old key
        conn.execute(update(aliases).where(aliases.c.id == alias_id).values(key=key))
    linked = select(BookAuthor.comic_id).where(BookAuthor.author_id.in_(touched))
    conn.execute(update(Comic.__table__).where(Comic.__table__.c.id.in_(linked)).values(authors_dirty=True))
    for source in into:
        _hand_over(conn, source, _last(into, source))
    return moved + sum(r.key != now[r.key] for r in rows)


def _last(into: dict[int, int], author_id: int) -> int:
    """Where an author ends up when the one it went into went into a third one."""
    seen = set()
    while author_id in into and author_id not in seen:
        seen.add(author_id)
        author_id = into[author_id]
    return author_id


def _hand_over(conn, source_id: int, target_id: int) -> None:
    """What the user or the AI wrote about an author whose last spelling another one has now."""
    authors, merges = Author.__table__, AuthorMerge.__table__
    if source_id == target_id:
        return
    rows = {r.id: r for r in conn.execute(select(authors).where(authors.c.id.in_((source_id, target_id))))}
    source, target = rows.get(source_id), rows.get(target_id)
    if source is None or target is None:
        return
    values = {}
    if source.bio and not target.bio:
        values |= {"bio": source.bio, "bio_source": source.bio_source, "bio_at": source.bio_at}
    if source.name_locked and not target.name_locked:
        values |= {"name": source.name, "name_locked": True}
    if values:
        conn.execute(update(authors).where(authors.c.id == target_id).values(**values))
    conn.execute(update(merges).where(merges.c.target_id == source_id).values(target_id=target_id))
    conn.execute(delete(BookAuthor.__table__).where(BookAuthor.__table__.c.author_id == source_id))
    conn.execute(delete(authors).where(authors.c.id == source_id))


def _rekey_pairs(conn, now: dict[str, str]) -> int:
    """The user's "Different people" under the keys of today (``now``: old key -> new key of the spellings there are;
    a pair of spellings no book has any more is read from its keys). Two spellings of one key cannot be kept apart."""
    pairs, moved = AuthorPair.__table__, 0
    stored = {(a, b) for a, b in conn.execute(select(pairs.c.key_a, pairs.c.key_b))}
    for a, b in sorted(stored):
        new = tuple(sorted(now.get(k) or author_key(k) or k for k in (a, b)))
        if new == (a, b):
            continue
        conn.execute(delete(pairs).where(pairs.c.key_a == a, pairs.c.key_b == b))
        if new[0] != new[1] and new not in stored:
            conn.execute(insert(pairs).values(key_a=new[0], key_b=new[1], created_at=_now()))
            stored.add(new)
        moved += 1
    return moved


# --- user actions -------------------------------------------------------------------------------------------------

def rename(db: Session, author: Author, name: str) -> None:
    """The user's display name (a rename, or "Use this spelling"): kept for good."""
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("The name cannot be empty")
    author.name = name[:255]
    author.name_locked = True
    db.flush()


def set_bio(db: Session, author: Author, bio: str | None) -> None:
    text = (bio or "").strip()
    author.bio = text or None
    author.bio_source = OWNER if text else None
    author.bio_at = _now()
    db.flush()


def merge(db: Session, target: Author, source: Author, by: str | None = None) -> AuthorMerge:
    """The user's merge: the source's spellings and books go to the target; the source is gone. One Undo."""
    if target.id == source.id:
        raise ValueError("An author cannot be merged into itself")
    aliases = list(db.scalars(select(AuthorAlias).where(AuthorAlias.author_id == source.id)))
    snapshot = {"name": source.name, "name_locked": bool(source.name_locked), "bio": source.bio,
                "bio_source": source.bio_source, "bio_given": not target.bio and bool(source.bio),
                "target_bio_source": target.bio_source,
                "aliases": [{"key": a.key, "spelling": a.spelling, "source": a.source} for a in aliases]}
    row = AuthorMerge(target_id=target.id, source_id=source.id, source_json=json.dumps(snapshot, ensure_ascii=False),
                      by=by)
    db.add(row)
    for a in aliases:
        a.author_id, a.source = target.id, MERGE
    for link_row in db.scalars(select(BookAuthor).where(BookAuthor.author_id == source.id)):
        if db.get(BookAuthor, (link_row.comic_id, target.id)) is None:
            db.add(BookAuthor(comic_id=link_row.comic_id, author_id=target.id, position=link_row.position,
                              spelling=link_row.spelling))
        db.delete(link_row)
    if not target.bio and source.bio:
        target.bio, target.bio_source, target.bio_at = source.bio, source.bio_source, source.bio_at
    db.flush()
    db.delete(source)
    db.flush()
    refresh_names(db, [target.id])
    return row


def undo_merge(db: Session, row: AuthorMerge) -> Author:
    """Brings the source back with its spellings (those still on the target) and relinks their books. The biography the
    target got from it goes with it, unless somebody wrote another one since."""
    if row.undone_at is not None:
        raise ValueError("This merge was undone already")
    snap = json.loads(row.source_json or "{}")
    author = Author(id=row.source_id if db.get(Author, row.source_id) is None else None,
                    name=snap.get("name") or "?", name_locked=bool(snap.get("name_locked")),
                    bio=snap.get("bio"), bio_source=snap.get("bio_source"))
    db.add(author)
    db.flush()
    keys = set()
    for a in snap.get("aliases") or []:
        # the key as it is made today, not the one of the version that merged
        alias = db.scalar(select(AuthorAlias).where(AuthorAlias.key == (author_key(a["spelling"]) or a["key"])))
        if alias is not None and alias.author_id == row.target_id:
            alias.author_id, alias.source = author.id, a.get("source") or AUTO
            keys.add(alias.key)
    target = db.get(Author, row.target_id)
    given = snap.get("bio") if snap.get("bio_given", True) else None  # a merge of an older version does not say
    if target is not None and given and (target.bio, target.bio_source) == (given, snap.get("bio_source")):
        target.bio, target.bio_source, target.bio_at = None, snap.get("target_bio_source"), None
    row.undone_at = _now()
    db.flush()
    relink_spellings(db, row.target_id, keys)
    return author


def separate(db: Session, author: Author, key: str) -> Author:
    """The user's "Separate this spelling": one spelling (and its books) becomes an author of its own, kept apart
    from the author's other spellings for good."""
    alias = db.scalar(select(AuthorAlias).where(AuthorAlias.key == key, AuthorAlias.author_id == author.id))
    if alias is None:
        raise LookupError("Spelling not found")
    others = list(db.scalars(select(AuthorAlias.key).where(AuthorAlias.author_id == author.id,
                                                           AuthorAlias.key != key)))
    if not others:
        raise ValueError("This is the author's only spelling")
    new = Author(name=display_form(alias.spelling)[:255])
    db.add(new)
    db.flush()
    alias.author_id, alias.source = new.id, OWNER
    for other in others:
        keep_apart(db, key, other)
    db.flush()
    relink_spellings(db, author.id, {key})
    return new


def keep_apart(db: Session, key_a: str, key_b: str) -> None:
    a, b = sorted((key_a, key_b))
    if a != b and db.get(AuthorPair, (a, b)) is None:
        db.add(AuthorPair(key_a=a, key_b=b))


def mark_different(db: Session, a: Author, b: Author) -> None:
    """The user's "Different people" on a row of the merge list: every spelling pair of the two kept apart."""
    keys_a = list(db.scalars(select(AuthorAlias.key).where(AuthorAlias.author_id == a.id)))
    keys_b = list(db.scalars(select(AuthorAlias.key).where(AuthorAlias.author_id == b.id)))
    for ka in keys_a:
        for kb in keys_b:
            keep_apart(db, ka, kb)
    db.flush()


# --- the user's list ---------------------------------------------------------------------------------------------

def _author_compat(a_spellings: list[str], b_spellings: list[str]) -> str | None:
    kinds = [compat(x, y) for x in a_spellings for y in b_spellings]
    if not kinds or None in kinds:
        return None
    return SAME if SAME in kinds else INITIALS if INITIALS in kinds else SURNAME


MAX_NAME_WORDS = 8  # full words of a name whose combinations are looked up; a longer one (a list of people) is compared


def _possible_pairs(spellings: dict[int, list[str]]) -> list[tuple[int, int]]:
    """The pairs of authors (``spellings`` by author id) ``compat`` can call one person: all full words of a spelling of
    one are words of a spelling of the other. Found by looking up every combination of a name's words, so the time grows
    with the number of names, not with its square (only the few names of many words are compared with all others)."""
    from itertools import combinations

    words = {i: {frozenset(_parts(s)[0]) for s in names} for i, names in spellings.items()}
    exact: dict[frozenset[str], set[int]] = defaultdict(set)
    for i, sets in words.items():
        for full in sets:
            exact[full].add(i)
    out: set[tuple[int, int]] = set()
    for i, sets in words.items():
        for full in sets:
            if len(full) > MAX_NAME_WORDS:
                parts = [other for other in exact if other and other <= full]
            else:
                parts = [frozenset(c) for n in range(1, len(full) + 1) for c in combinations(full, n)]
            out |= {(min(i, j), max(i, j)) for part in parts for j in exact.get(part, ()) if j != i}
    return sorted(out)


def merge_proposals(db: Session) -> list[dict]:
    """"Authors to merge": pairs of authors that can be one person (every spelling of one fits every spelling of the
    other, ``compat``), not kept apart by the user. ``ambiguous``: one of them could also be another author ("A.
    Sapkowski" with "Andrzej" and "Anna"). The suggested target is the fuller name (then the one with more books)."""
    aliases: dict[int, list[AuthorAlias]] = defaultdict(list)
    for a in db.scalars(select(AuthorAlias)):
        aliases[a.author_id].append(a)
    authors = {a.id: a for a in db.scalars(select(Author))}
    books = dict(db.execute(select(BookAuthor.author_id, func.count()).group_by(BookAuthor.author_id)).all())
    apart = {(a, b) for a, b in db.execute(select(AuthorPair.key_a, AuthorPair.key_b)).all()}
    pairs: dict[tuple[int, int], str] = {}
    for x, y in _possible_pairs({i: [r.spelling for r in rows] for i, rows in aliases.items() if i in authors}):
        kind = _author_compat([r.spelling for r in aliases[x]], [r.spelling for r in aliases[y]])
        if kind is not None and not any(tuple(sorted((r.key, s.key))) in apart
                                        for r in aliases[x] for s in aliases[y]):
            pairs[(x, y)] = kind
    partners: Counter = Counter()
    for x, y in pairs:
        partners[x] += 1
        partners[y] += 1

    def card(author_id: int) -> dict:
        a = authors[author_id]
        return {"id": a.id, "name": a.name, "books": books.get(a.id, 0),
                "spellings": sorted({r.spelling for r in aliases[a.id]})}

    out = []
    for (x, y), kind in pairs.items():
        rank_x = max(_rank(r.spelling, books.get(x, 0)) for r in aliases[x])
        rank_y = max(_rank(r.spelling, books.get(y, 0)) for r in aliases[y])
        target, source = (x, y) if rank_x >= rank_y else (y, x)
        out.append({"key": f"{min(x, y)}-{max(x, y)}", "target": card(target), "source": card(source), "why": kind,
                    "ambiguous": partners[x] > 1 or partners[y] > 1})
    out.sort(key=lambda r: (r["ambiguous"], r["target"]["name"].casefold(), r["source"]["name"].casefold()))
    return out


# --- views ----------------------------------------------------------------------------------------------------------

def of_name(db: Session, name: str) -> Author | None:
    """The author a clicked name stands for (its alias), or None."""
    key = author_key(name or "")
    alias = db.scalar(select(AuthorAlias).where(AuthorAlias.key == key)) if key else None
    return db.get(Author, alias.author_id) if alias is not None else None


def view(db: Session, author: Author) -> dict:
    aliases = list(db.scalars(select(AuthorAlias).where(AuthorAlias.author_id == author.id)
                              .order_by(AuthorAlias.spelling)))
    merges = list(db.scalars(select(AuthorMerge).where(AuthorMerge.target_id == author.id,
                                                       AuthorMerge.undone_at.is_(None)).order_by(AuthorMerge.id)))
    return {
        "id": author.id, "name": author.name, "name_locked": bool(author.name_locked),
        "bio": author.bio, "bio_source": author.bio_source,
        "bio_by_ai": bool(author.bio_source and author.bio_source.startswith("ai")),
        "aliases": [{"key": a.key, "spelling": a.spelling, "source": a.source} for a in aliases],
        "books": db.scalar(select(func.count()).select_from(BookAuthor).where(BookAuthor.author_id == author.id)) or 0,
        "merges": [{"id": m.id, "name": (json.loads(m.source_json or "{}") or {}).get("name"),
                    "at": m.created_at.isoformat() if m.created_at else None} for m in merges],
    }


def book_ids(db: Session, author_id: int) -> list[int]:
    return list(db.scalars(select(BookAuthor.comic_id).where(BookAuthor.author_id == author_id)))


def in_open_library(comic_id):
    """A condition: this book is in a library every user may see (not the Dump, not switched off)."""
    from .library import hidden_library_ids

    return comic_id.in_(select(Comic.id).where(Comic.library_id.not_in(hidden_library_ids())))


def has_open_book(db: Session, author: Author) -> bool:
    return db.scalar(select(BookAuthor.comic_id).where(
        BookAuthor.author_id == author.id, in_open_library(BookAuthor.comic_id)).limit(1)) is not None


def listing(db: Session, q: str | None = None, *, everything: bool = True) -> list[dict]:
    """Authors with books, most books first (the Books library's author filter). ``everything`` False: only the
    books of libraries every user may see count."""
    query = select(Author.id, Author.name, func.count(BookAuthor.comic_id)) \
        .join(BookAuthor, BookAuthor.author_id == Author.id)
    if not everything:
        query = query.where(in_open_library(BookAuthor.comic_id))
    rows = db.execute(query.group_by(Author.id)).all()
    words = name_words(q or "")
    out = [{"id": i, "name": n, "books": c} for i, n, c in rows
           if not words or all(w in " ".join(name_words(n)) for w in words)]
    return sorted(out, key=lambda r: (r["name"].casefold()))


def authors_of_books(db: Session, ids: list[int]) -> dict[int, list[dict]]:
    """{book id: [{id, name, spelling}]} in the book's order (one query)."""
    out: dict[int, list[dict]] = defaultdict(list)
    if not ids:
        return out
    rows = db.execute(select(BookAuthor.comic_id, BookAuthor.spelling, Author.id, Author.name)
                      .join(Author, Author.id == BookAuthor.author_id)
                      .where(BookAuthor.comic_id.in_(ids)).order_by(BookAuthor.comic_id, BookAuthor.position)).all()
    for cid, spelling, aid, name in rows:
        out[cid].append({"id": aid, "name": name, "spelling": spelling})
    return out


# --- for other parts (0.56 ISBN metadata) ---------------------------------------------------------------------------

def set_book_authors(db: Session, book: Comic, names: list[str], source: str) -> bool:
    """An outside source's authors for a book (``source`` e.g. "isbn"): written only when the book names nobody, or only a
    guess of the file name (``library.unsure_fields``), and the user did not lock its creators; never the user's. Links
    them at once. Returns whether it wrote."""
    from .library import locked_fields, settle, unsure_fields

    names = clean_names(db, names, publisher=book.publisher_name)[:4]  # the one rule
    guess = "creators" in unsure_fields(book) and source != "filename"
    if not names or "creators" in locked_fields(book) or (book_names(book) and not guess):
        return False
    try:
        creators = json.loads(book.creators_json or "{}")
    except ValueError:
        creators = {}
    creators = creators if isinstance(creators, dict) else {}
    creators["author"] = names
    book.creators_json = json.dumps(creators, ensure_ascii=False)
    settle(book, "creators")
    log.info("Book %s: authors from %s", book.id, source)
    link(db, book)
    return True


def set_formats_authors(db: Session, book: Comic, names: list[str]) -> list[int]:
    """The authors a Dump proposal showed for a book (its lead format's, or the library
    book's) written to every format of the book (its own row and its other formats; never an attachment) as a
    non-user value. A row whose creators are locked keeps them; when the book's own row is locked, its (the
    user's) names are the ones the other formats get. Returns the ids of the rows written."""
    from .book_files import children
    from .library import locked_fields

    if "creators" in locked_fields(book):
        names = book_names(book)
    names = [n for n in names if n]
    if not names:
        return []
    keys = [author_key(n) for n in names]
    rows = [book, *(c for c in children(db, book) if c.file_role == "format")]
    done = []
    for row in rows:
        if "creators" in locked_fields(row) or [author_key(n) for n in book_names(row)] == keys:
            continue
        try:
            creators = json.loads(row.creators_json or "{}")
        except ValueError:
            creators = {}
        creators = creators if isinstance(creators, dict) else {}
        creators.pop("writer", None)
        creators["author"] = list(names)
        row.creators_json = json.dumps(creators, ensure_ascii=False)
        link(db, row)
        done.append(row.id)
    return done


def set_by_owner(db: Session, book: Comic, names: list[str]) -> None:
    """The user's authors of a book (the Dump's Author field on accept): written and locked ("creators")."""
    from .library import lock

    try:
        creators = json.loads(book.creators_json or "{}")
    except ValueError:
        creators = {}
    creators = creators if isinstance(creators, dict) else {}
    creators.pop("writer", None)
    creators["author"] = names
    book.creators_json = json.dumps(creators, ensure_ascii=False)
    lock(book, "creators")
    link(db, book)
