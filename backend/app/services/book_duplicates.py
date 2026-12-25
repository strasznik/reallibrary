"""0.56: duplicates among books (the Books library and the Dump's e-books), on the existing Duplicates page.

Copies of the same bytes are found already by the comic detection ("identical"). Here, between different book rows:

* ``book_isbn`` (same ISBN): one book's primary ISBN is the other's primary ISBN or one of its alternates (a print and
  an e-book ISBN of one edition). Two alternates alone never join two books: copyright pages list ISBNs of other
  books too (a series set, "by the same author"). Neither does an alternate between two books with primary ISBNs of
  their own and years more than ``YEARS_APART`` apart: a new edition names the one before it.
* ``book_title`` (same title and author): the same folded title (case, diacritics, punctuation) and the same first
  author (0.56 part 1's author entity when the spelling is linked: initials and the user's merges count; else
  ``authors.author_key``: name order ignored), and nothing says they are other editions: no two
  different primary ISBNs, years at most one apart, and a similar size (the printed page counts within
  ``PAGES_CLOSE`` when both are known, else file sizes within ``SIZE_FACTOR``).
* ``book_edition`` (other editions): the same title and author, but different ISBNs or years: shown so the user sees
  them, nothing is ticked and "Keep the best" keeps every copy (``EDITION``); the user may still tick one by hand.

What is never a duplicate: the same book's other formats and attachments (rows with ``book_id``, left out like for
comics), another volume (``book_identity.volumes_differ``: volumes may share their set's ISBN, or the cycle's name as
their title), and copies of another file type family (an EPUB and a PDF of one title are two formats of one book that
should be linked, not trashed: ``family``). The language rules of the comic duplicates hold (another language stays).
A book row that carries other formats or attachments is never trashed from here (``has_children``).

The best copy (``ranked``): the app's preferred format (``book_files.PREFERRED``: EPUB first), then completeness (more
files of the book: formats and attachments linked to it), then metadata richness (``richness``), then a library copy
before a Dump copy, then the larger file, then the older row.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable
from itertools import combinations

from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from ..models import Comic

REASONS = ("book_isbn", "book_title", "book_edition")
EDITION = "Another edition of the book"
HAS_FILES = "A book with other formats or attachments linked: trash it from its own page"
PAGES_CLOSE = 0.10
SIZE_FACTOR = 3.0
YEARS_APART = 1

# 0.74 (AZW3 is another format): AZW3 (KF8) is a format of its own, not another quality of the
# MOBI family (it showed in the Dump as one more version next to the MOBI); .azw (the old MOBI container) stays with MOBI
FAMILIES = {".epub": "epub", ".kepub": "epub", ".mobi": "kindle", ".azw": "kindle", ".azw3": "azw3",
            ".prc": "kindle", ".pdb": "kindle", ".fb2": "fb2", ".fb2.zip": "fb2", ".djvu": "djvu", ".djv": "djvu",
            ".cbz": "pages", ".cbr": "pages", ".cb7": "pages", ".cbt": "pages"}

# what the best copy's badge says (the UI translates them)
PREFERRED_FORMAT = "Preferred format"
MORE_FILES = "More files of the book"
MORE_METADATA = "More metadata"
LIBRARY_COPY = "Library copy"
LARGER_FILE = "Largest file"


def is_book_reason(reason: str | None) -> bool:
    return reason in REASONS


def family(comic: Comic) -> str:
    return FAMILIES.get(comic.file_ext, comic.file_ext or "")


def is_book_row(comic: Comic) -> bool:
    """A book's own row in Books, or an e-book waiting in the Dump."""
    lib = comic.library
    if lib is None or comic.book_id is not None or comic.format == "attachment" or comic.file_role == "attachment":
        return False
    return lib.kind == "book" or (lib.is_dump and comic.format == "book")


def _isbns(comic: Comic) -> tuple[str | None, set[str]]:
    from .isbn import alternates

    return comic.isbn, set(alternates(comic))


def _years_apart(a: Comic, b: Comic) -> bool:
    return bool(a.year and b.year and abs(a.year - b.year) > YEARS_APART)


def same_isbn(a: Comic, b: Comic) -> bool:
    """One ISBN names both; never two volumes, which may both carry the ISBN of their set."""
    from .book_identity import volumes_differ

    pa, aa = _isbns(a)
    pb, ab = _isbns(b)
    return bool((pa and (pa == pb or pa in ab)) or (pb and pb in aa)) and not volumes_differ(a, b)


def isbn_copies(a: Comic, b: Comic) -> bool:
    """Two files of one type and one ISBN: the same edition."""
    return same_isbn(a, b) and not (a.isbn and b.isbn and a.isbn != b.isbn and _years_apart(a, b))


def joined_by_isbn(comics: list[Comic]) -> bool:
    """Whether ``isbn_copies`` links all of them, directly or through another one."""
    by_id = {c.id: c for c in comics}
    groups = _components(sorted(by_id), lambda a, b: isbn_copies(by_id[a], by_id[b]))
    return len(groups) == 1 and len(groups[0]) == len(by_id)


def author_ids(db: Session | None, comics: list[Comic]) -> dict[str, int]:
    """0.56 part 1: ``authors.author_key`` of each book's first author -> its author entity (``author_aliases``), so
    an initials spelling joined to its author ("A. Sapkowski") and the user's merges count as one author."""
    from .authors import author_key
    from .book_authors import book_names

    keys = {author_key(names[0]) for c in comics if (names := book_names(c))} - {""}
    if db is None or not keys:
        return {}
    from ..models import AuthorAlias

    out: dict[str, int] = {}
    ordered = sorted(keys)
    for n in range(0, len(ordered), 500):
        rows = db.execute(select(AuthorAlias.key, AuthorAlias.author_id).where(AuthorAlias.key.in_(ordered[n:n + 500])))
        out.update({key: author_id for key, author_id in rows})
    return out


def identity(comic: Comic, authors: dict[str, int] | None = None) -> tuple[str, str] | None:
    """(folded title, author) or None when either is missing. The author is its entity (``author_ids``) when the
    spelling is linked to one, else its ``authors.author_key`` (a book not linked yet)."""
    from .authors import author_key
    from .book_authors import book_names
    from .isbn_lookup import fold_title

    title = fold_title(comic.title)
    names = book_names(comic)
    key = author_key(names[0]) if names else ""
    if not title or not key:
        return None
    author_id = (authors or {}).get(key)
    return title, (f"#{author_id}" if author_id is not None else key)


def other_edition(a: Comic, b: Comic) -> bool:
    ea, eb = getattr(a, "edition", None), getattr(b, "edition", None)
    if ea and eb and ea.casefold() != eb.casefold():  # "Wydanie II" vs "Wydanie III", out of the title
        return True
    if a.isbn and b.isbn and not same_isbn(a, b):
        return True
    return _years_apart(a, b)


def similar_size(a: Comic, b: Comic) -> bool:
    if a.print_pages and b.print_pages:
        return abs(a.print_pages - b.print_pages) <= PAGES_CLOSE * max(a.print_pages, b.print_pages)
    sa, sb = a.file_size or 0, b.file_size or 0
    if not sa or not sb:
        return True
    return max(sa, sb) <= SIZE_FACTOR * min(sa, sb)


def _components(ids: list[int], linked, among: Iterable[Collection[int]] = ()) -> list[list[int]]:
    """The groups that ``linked`` pairs hold together. ``among``: the sets in which such pairs can be, when they are known
    (books that share an ISBN); every pair of a big library would take minutes."""
    parent = {i: i for i in ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for some in among or [ids]:
        for a, b in combinations(some, 2):
            if find(a) != find(b) and linked(a, b):
                parent[find(a)] = find(b)
    groups: dict[int, list[int]] = defaultdict(list)
    for i in ids:
        groups[find(i)].append(i)
    return [sorted(g) for g in groups.values() if len(g) > 1]


def find(comics: list[Comic], grouped_pairs: set[frozenset[int]]) -> list[tuple[str, list[int]]]:
    """The book groups among ``comics`` (the duplicate detection's list), skipping sets already grouped by a comic
    reason (``grouped_pairs``, updated)."""
    from .book_identity import volumes_differ

    books = [c for c in comics if is_book_row(c)]
    by_id = {c.id: c for c in books}
    out: list[tuple[str, list[int]]] = []

    def known(ids: list[int]) -> bool:
        return all(frozenset((a, b)) in grouped_pairs for a in ids for b in ids if a != b)

    def add(reason: str, ids: list[int]) -> None:
        if not known(ids):
            out.append((reason, ids))
            grouped_pairs.update(frozenset((a, b)) for a in ids for b in ids if a != b)

    authors = author_ids(object_session(books[0]) if books else None, books)
    per_family: dict[str, list[Comic]] = defaultdict(list)
    for c in books:
        per_family[family(c)].append(c)
    for members in per_family.values():
        # 1. same ISBN (only rows that carry one; buckets by every ISBN they name keep the pairs few)
        by_isbn: dict[str, set[int]] = defaultdict(set)
        for c in members:
            primary, alts = _isbns(c)
            for value in ({primary} | alts) - {None}:
                by_isbn[value].add(c.id)
        shared = [sorted(ids) for ids in by_isbn.values() if len(ids) > 1]
        near = sorted({i for ids in shared for i in ids})
        for ids in _components(near, lambda a, b: isbn_copies(by_id[a], by_id[b]), shared):
            add("book_isbn", ids)
        # 2. same title and author: duplicates when nothing tells them apart, other editions otherwise
        by_identity: dict[tuple, list[int]] = defaultdict(list)
        for c in members:
            if (key := identity(c, authors)) is not None:
                by_identity[key].append(c.id)
        volumes = [ids for one_title in by_identity.values() for ids in
                   _components(sorted(one_title), lambda a, b: not volumes_differ(by_id[a], by_id[b]))]
        for ids in volumes:
            same = _components(ids, lambda a, b: not other_edition(by_id[a], by_id[b])
                               and similar_size(by_id[a], by_id[b]))
            for group in same:
                add("book_title", group)
            in_same = {i for g in same for i in g}
            editions = len(same) + len([i for i in ids if i not in in_same])
            if editions > 1:  # copies something tells apart (ISBN, year, size): shown as editions, none ticked
                add("book_edition", ids)
    return out


# --- the best copy ----------------------------------------------------------------------------------------------

def children_counts(db: Session, ids: list[int]) -> dict[int, int]:
    """Live formats and attachments linked to each of ``ids``."""
    out: dict[int, int] = {}
    for n in range(0, len(ids), 900):
        rows = db.execute(select(Comic.book_id, func.count()).where(
            Comic.book_id.in_(ids[n:n + 900]), Comic.trashed.is_(False), Comic.missing.is_(False)).group_by(Comic.book_id))
        out.update({book_id: count for book_id, count in rows})
    return out


def has_children(comic: Comic) -> bool:
    db = object_session(comic)
    return bool(db is not None and children_counts(db, [comic.id]).get(comic.id))


def richness(comic: Comic) -> int:
    """How much the app knows about the book: one point per filled field."""
    from .book_authors import book_names
    from .book_cycles import has_cycle

    points = [comic.title, book_names(comic), comic.year, comic.publisher_name,
              (comic.summary or "").strip(), comic.isbn, comic.language, has_cycle(comic),
              comic.book_type, comic.cover_source not in ("placeholder",),
              any(t.kind == "tag" for t in comic.tags)]
    return sum(1 for p in points if p)


def _key(comic: Comic, children: dict[int, int]) -> tuple:
    from .book_files import PREFERRED

    fmt = PREFERRED.index(comic.file_ext) if comic.file_ext in PREFERRED else len(PREFERRED)
    in_library = not (comic.library is not None and comic.library.is_dump)
    return (-fmt, children.get(comic.id, 0), richness(comic), in_library, comic.file_size or 0, -comic.id)


_PARTS = (PREFERRED_FORMAT, MORE_FILES, MORE_METADATA, LIBRARY_COPY, LARGER_FILE)


def _children(comics: list[Comic]) -> dict[int, int]:
    db = object_session(comics[0]) if comics else None
    return children_counts(db, [c.id for c in comics]) if db is not None else {}


def ranked(comics: list[Comic], children: dict[int, int] | None = None) -> list[Comic]:
    """``children``: ``children_counts`` of the copies when a list has read them for all its groups."""
    children = _children(comics) if children is None else children
    return sorted(comics, key=lambda c: _key(c, children), reverse=True)


def best_of(comics: list[Comic], children: dict[int, int] | None = None) -> dict[int, dict]:
    """Like ``quality.best_of`` for book groups: the best copy only when it beats another by something else than
    its row's age; "lower_quality" for a copy beaten on format, files or metadata."""
    out = {c.id: {"best": False, "lower_quality": False, "quality_reason": None} for c in comics}
    if len(comics) < 2:
        return out
    children = _children(comics) if children is None else children
    order = sorted(comics, key=lambda c: _key(c, children), reverse=True)
    top = _key(order[0], children)
    reasons: set[str] = set()
    for c in order[1:]:
        k = _key(c, children)
        for n, (a, b) in enumerate(zip(top[:5], k[:5])):
            if a != b:
                reasons.add(_PARTS[n])
                out[c.id]["lower_quality"] = n < 3
                break
    if reasons:
        out[order[0].id] = {"best": True, "lower_quality": False,
                            "quality_reason": [p for p in _PARTS if p in reasons]}
    return out
