"""A book, its attachment and its format and size variants form one group in the Dump (their names are usually
similar): every Dump file of ONE book is ONE frame on the Dump page: the main file, its
other formats (EPUB + PDF + MOBI ...), its quality versions (the same format in another size, 0.59/0.66) and its
attachments (ZIP/RAR/7Z, services/dump_attachments.py). Before, a frame was one series key
(``organizer.dump_group_keys``) and a book without a cycle has its own title as series, so an attachment, two formats
whose metadata titles differ ("X. Y" vs "X - y") and two quality versions of different names each made a frame of their
own.

Which Dump files are one book (``one_book``, ``components``): only Dump files proposed into a Books library (comics,
manga, magazines are unchanged), never across target libraries, never a file already linked to a book. The rules are the
app's own:

* attachment: the Dump book of its folder ``book_files.match_key`` names (``dump_attachments.book_for``: the same name;
  else the longest book name it starts with + separator; else the one book name that is its own + separator + more);
* format or quality version by metadata (any folder): the same folded title (or its part before a subtitle against
  the other's whole title: ``dump_books.titles_meet``) AND a shared ISBN (the file's or its name's) or the main
  author of one among the other's authors (``dump_books.same_book_formats``, here also for the same file type: a
  quality version);
* format or quality version by name (same folder only; ``same_name``): the names cleaned (``name_info``: case,
  diacritics, separators, a shop/source suffix "-ebookpoint", an Anna's Archive name's title, copy and quality tags
  at the end "(1)", "copy", "small", "300dpi") are equal; or equal without their parenthesised parts ("X (Polish
  Edition)"); or one is the other plus the author's name ("Title - Author"); or the same words in another order; or
  they are very similar (``difflib`` ratio >= ``SIMILAR``, within a block of the same first two words), and in every
  case the numbers in the names agree (volume, part, "tom 2", "wydanie ii": ``numbers``) and so do their years when
  both names give one;
* same stem, another type, same folder (``dump_books.format_siblings``' first rule).

Guards, any one keeps two files apart (``apart``): another edition (``book_duplicates.other_edition``: editions, two
primary ISBNs, years more than one apart), another volume number (the proposals', or one has a volume and the names'
numbers differ), another known language (one file = one language), the user's "a book of
its own" (``dump_books.OWN_BOOK`` on the card, ``book_files.LOCK`` on the file), or a title the user typed on one of
them that differs from the other's proposal (the way to split a frame the rules joined).

The frame's key: the group (``dump_group_keys``' key) of the book's files with the most book files in it, ties going to
the group of the files' ``dump_books.name_lead`` (so the frame shows the book's name), then the smaller key. Only the
book's files move into it; the other files of their series keys stay where they were.

Cost: in memory over the rows the grouping already has, bucketed (folder + cleaned name / name prefixes / first
words, ISBN, whole folded title), never a query. ``tokens`` lists each file's buckets for ``dump_cache``'s patch (own
and probe tokens): two files ``components`` joins always meet in them, so a patch that takes in every file meeting the
files it regroups gives what a full pass gives, buckets included (services/dump_cache.py). The order of the work is
fixed (comic ids, bucket keys), so a patch and a full pass decide alike.
"""

from __future__ import annotations

import difflib
import functools
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from ..models import FMT_ATTACHMENT, FMT_BOOK, KIND_BOOK, ROLE_ATTACHMENT, Comic, OrganizeItem

SIMILAR = 0.9  # difflib ratio of two cleaned names that are one book (see ``same_name``)
MIN_NAME = 4  # a cleaned name shorter than this (letters and digits) never joins by name
MAX_BUCKET = 120  # metadata buckets larger than this are not compared pairwise (a common title: names decide)

# a shop or source at the end of a name ("-ebookpoint", " - helion", "_lingo"); books.shop_suffixes() + a few more
_MORE_SOURCES = ("helion", "onepress", "sensus", "septem", "nexto", "woblink", "legimi", "publio", "virtualo",
                 "empik", "ebook", "e-book", "retail", "z-library", "zlibrary", "libgen", "annas archive")
# copy and quality tags at the end of a name ("Title (1)", "Title copy", "Title - small", "Title_300dpi")
_QUALITY = ("copy", "kopia", "small", "big", "large", "mini", "hq", "lq", "hd", "sd", "compressed", "optimized",
            "optimised", "scan", "scanned", "ocr", "lowres", "low res", "highres", "high res", "low", "high",
            "medium", "web", "print")
_ROMAN_AFTER = re.compile(r"\b(?:wydanie|wyd|edition|ed|vol|volume|tom|t|part|pt|cz|czesc|ksiega|book)\s*\.?\s*"
                          r"([ivxlc]{1,6})\b")
_ISBN_LIKE = re.compile(r"(?<!\d)(?:97[89][\s-]?)?(?:\d[\s-]?){9}[\dx](?!\d)")
_YEAR = re.compile(r"(?<!\d)(1[89]\d\d|20\d\d)(?!\d)")
_WORDS = re.compile(r"[\W_]+")
_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").replace("ł", "l").replace("Ł", "L"))
    return "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()


def _tags_pattern(shops: frozenset[str]) -> re.Pattern:
    words = sorted({*(s.replace("_", " ") for s in shops), *_MORE_SOURCES, *_QUALITY}, key=len, reverse=True)
    alt = "|".join(re.escape(w).replace(r"\ ", r"[\s_-]+").replace(r"\-", r"[\s_-]?") for w in words)
    # after a separator (never a bare space: "Body Scan" is a title), or in brackets, or "copy" after a space
    # a shop written with its domain ("-Ebookpoint.pl", "_helion.pl", "-woblink.com") is the same shop
    return re.compile(r"(?:[\s]*[-–_.]+[\s]*|\s*[(\[]\s*)(?:" + alt + r"|\d{2,4}\s*dpi)"
                      r"(?:\s*\.\s*(?:com\.pl|pl|com|eu|net|org))?\s*[)\]]?\s*$"
                      r"|\s*[(\[]\s*\d{1,2}\s*[)\]]\s*$|\s+(?:copy|kopia)\s*$", re.I)


_TAGS: tuple[frozenset[str], re.Pattern] | None = None  # (the shops it was built for, the pattern)


@dataclass(frozen=True)
class NameInfo:
    norm: str  # the cleaned name: folded words joined by one space
    core: str  # the same without its parenthesised / bracketed parts
    words: tuple[str, ...]
    numbers: tuple[int, ...]  # the numbers in it (digits, roman numerals after "tom", "wydanie", ...), sorted
    years: tuple[int, ...]


def _roman(text: str) -> int | None:
    total, prev = 0, 0
    for ch in reversed(text):
        value = _ROMAN.get(ch)
        if value is None:
            return None
        total += -value if value < prev else value
        prev = max(prev, value)
    return total or None


def name_info(file_name: str) -> NameInfo:
    """The cleaned form of a book file's name (see the module's text)."""
    from .books import shop_suffixes

    return _name_info(file_name, shop_suffixes())


@functools.lru_cache(maxsize=50_000)
def _name_info(file_name: str, shops: frozenset[str]) -> NameInfo:
    global _TAGS
    from .books import _annas_archive, file_stem

    if _TAGS is None or _TAGS[0] != shops:
        _TAGS = (shops, _tags_pattern(shops))
    tags = _TAGS[1]
    stem = file_stem(file_name or "").strip()
    annas = _annas_archive(stem)
    if annas is not None and annas.get("title"):
        stem = annas["title"]
    text = _fold(stem).strip()
    while True:
        cut = tags.sub("", text).strip()
        if cut == text or not _WORDS.sub("", cut):
            break
        text = cut
    text = _ISBN_LIKE.sub(" ", text)
    years = tuple(sorted(int(y) for y in _YEAR.findall(text)))
    no_years = _YEAR.sub(" ", text)
    numbers = [int(d) for d in re.findall(r"\d+", no_years)]
    numbers += [n for r in _ROMAN_AFTER.findall(no_years) if (n := _roman(r))]
    words = tuple(w for w in _WORDS.split(text) if w)
    core_text = re.sub(r"[(\[][^)\]]*[)\]]", " ", text)
    return NameInfo(norm=" ".join(words), core=" ".join(w for w in _WORDS.split(core_text) if w), words=words,
                    numbers=tuple(sorted(numbers)), years=years)


def _long_enough(text: str) -> bool:
    return len(text.replace(" ", "")) >= MIN_NAME


def _numbers_agree(a: NameInfo, b: NameInfo) -> bool:
    """The same numbers; years only when both names carry one, then the same ("Kalendarz 2019" / "2020")."""
    return a.numbers == b.numbers and not (a.years and b.years and set(a.years) != set(b.years))


def same_name(a: NameInfo, b: NameInfo, authors: set[str] = frozenset()) -> bool:
    """Two names of one folder that are one book by name alone (``authors``: ``authors.author_key`` of both files'
    authors, for "Title - Author" next to "Title"). The numbers must agree first."""
    if not (_long_enough(a.norm) and _long_enough(b.norm)) or not _numbers_agree(a, b):
        return False
    if a.norm == b.norm or (a.core and a.core == b.core and _long_enough(a.core)):
        return True
    if len(a.words) >= 2 and sorted(a.words) == sorted(b.words):
        return True  # "Title - Author" / "Author - Title"
    short, long_ = (a, b) if len(a.words) <= len(b.words) else (b, a)
    n = len(short.words)
    if authors and n < len(long_.words):
        from .authors import author_key

        for extra in (long_.words[n:] if long_.words[:n] == short.words else None,
                      long_.words[:-n] if long_.words[-n:] == short.words else None):
            if extra and author_key(" ".join(extra)) in authors:
                return True
    return difflib.SequenceMatcher(None, a.norm, b.norm, autojunk=False).ratio() >= SIMILAR


# --- the rows -------------------------------------------------------------------------------------------------------

@dataclass(eq=False)
class Row:
    item: OrganizeItem
    comic: Comic
    attachment: bool
    folder: str
    key: str  # book_files._key of the file name
    name: NameInfo | None = None  # books only
    titles: set[str] = field(default_factory=set)
    full: set[str] = field(default_factory=set)  # the whole titles (no cut before a subtitle)
    isbns: set[str] = field(default_factory=set)
    authors: list[str] = field(default_factory=list)
    edited: set[str] = field(default_factory=set)


def _edited(item: OrganizeItem) -> set[str]:
    try:
        return set(json.loads(item.edited_json or "[]"))
    except (TypeError, ValueError):
        return set()


def eligible(item: OrganizeItem | None, comic: Comic, kind_of) -> str | None:
    """"book" or "attachment" for a Dump file proposed into a Books library (``kind_of``: library id -> kind or
    None), else None."""
    from .book_files import is_attachment_type
    from .dump_attachments import _loose_attachment

    if item is None or comic is None or comic.book_id is not None or comic.missing or comic.trashed \
            or not item.library_id or kind_of(item.library_id) != KIND_BOOK:
        return None
    if comic.format == FMT_ATTACHMENT:
        return "attachment" if _loose_attachment(comic) else None
    if (item.format or comic.format) != FMT_BOOK or comic.file_role == ROLE_ATTACHMENT \
            or is_attachment_type(comic.file_name):
        return None
    return "book"


def _row(item: OrganizeItem, comic: Comic, kind: str) -> Row:
    from .book_files import _key, own_key
    from .dump_books import _author_keys, _fold_titles, _full_titles, _isbns

    # an attachment's name without its marker word ("X-dodatek.zip" as "X")
    row = Row(item=item, comic=comic, attachment=kind == "attachment", folder=str(Path(comic.path).parent),
              key=own_key(comic.file_name) if kind == "attachment" else _key(comic.file_name), edited=_edited(item))
    if not row.attachment:
        row.name = name_info(comic.file_name)
        row.titles = _fold_titles(comic)
        row.full = _full_titles(comic)
        row.isbns = _isbns(comic)
        row.authors = _author_keys(comic)
    return row


def _own_book(row: Row) -> bool:
    from .book_files import LOCK
    from .dump_books import OWN_BOOK
    from .library import locked_fields

    return OWN_BOOK in row.edited or LOCK in locked_fields(row.comic)


def apart(a: Row, b: Row) -> bool:
    """Something says these two book files are not one book (see the module's text)."""
    from .book_duplicates import other_edition
    from .dump_books import known_language
    from .isbn_lookup import fold_title

    if a.item.library_id != b.item.library_id or other_edition(a.comic, b.comic):
        return True
    if known_language(a.comic) and known_language(b.comic) and a.comic.language != b.comic.language:
        return True
    if _own_book(a) or _own_book(b):
        return True
    if _volume(a) is not None and _volume(b) is not None and _volume(a) != _volume(b):
        return True  # volume 2 is another book than volume 1 or than the cycle's first one ("X - tom 2" / "X")
    if (_volume(a) is None) != (_volume(b) is None) and a.name is not None and b.name is not None \
            and a.name.numbers != b.name.numbers:
        return True  # one has a volume its name says ("X - tom 2"), the other none
    typed = "title" in a.edited or "title" in b.edited
    return typed and fold_title(a.item.title) != fold_title(b.item.title)


def _volume(row: Row) -> float | None:
    from .filename_parser import number_value

    return number_value(row.item.number if row.item.number is not None else row.comic.number)


def _same_by_metadata(a: Row, b: Row) -> bool:
    from .dump_books import titles_meet

    if not titles_meet(a.titles, a.full, b.titles, b.full):
        return False
    if a.isbns & b.isbns:
        return True
    return bool(a.authors and b.authors and (a.authors[0] in b.authors or b.authors[0] in a.authors))


def _same_by_name(a: Row, b: Row) -> bool:
    if a.folder != b.folder or a.name is None or b.name is None:
        return False
    if a.key == b.key and a.comic.file_ext != b.comic.file_ext:
        return True  # format_siblings' first rule: same stem, another type
    return same_name(a.name, b.name, {*a.authors, *b.authors})


def same_by_name(comic: Comic, item: OrganizeItem | None, other: Comic, other_item: OrganizeItem | None) -> bool:
    """``dump_books.format_siblings``: two Dump books of one folder that are one book by their names (``same_name``),
    nothing keeping them apart (``apart``)."""
    if item is None or other_item is None:
        return False
    a, b = _row(item, comic, "book"), _row(other_item, other, "book")
    return a.folder == b.folder and not apart(a, b) and same_name(a.name, b.name, {*a.authors, *b.authors})


def one_book(a: Row, b: Row) -> bool:
    """Two Dump book files (not attachments) that are one book."""
    return not apart(a, b) and (_same_by_name(a, b) or _same_by_metadata(a, b))


# --- the union ------------------------------------------------------------------------------------------------------

class _Union:
    """Union-find over the rows; two books are never joined when any file of one is kept ``apart`` from any file of
    the other (a~b and b~d by title and author never make a and d of other ISBNs one book)."""

    def __init__(self, rows: list[Row]):
        self.parent = {r.comic.id: r.comic.id for r in rows}
        self.members = {r.comic.id: [r] for r in rows}

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def join(self, a: Row, b: Row) -> None:
        ra, rb = self.find(a.comic.id), self.find(b.comic.id)
        if ra == rb:
            return
        books_a = [r for r in self.members[ra] if not r.attachment]
        books_b = [r for r in self.members[rb] if not r.attachment]
        if any(apart(x, y) for x in books_a for y in books_b):
            return
        low, high = min(ra, rb), max(ra, rb)
        self.parent[high] = low
        self.members[low] += self.members.pop(high)


def _pairs(members: list[Row], union: _Union, test) -> None:
    for n, a in enumerate(members):
        for b in members[n + 1:]:
            if union.find(a.comic.id) != union.find(b.comic.id) and test(a, b):
                union.join(a, b)


def _name_blocks(row: Row) -> list[tuple]:
    """The buckets in which a book's name is compared with the names of its folder."""
    name = row.name
    out = [("n", name.norm), ("c", name.core), ("s", " ".join(sorted(name.words))), ("k", row.key),
           ("b", " ".join(name.words[:2]))]
    out += [("p", " ".join(name.words[:k])) for k in range(1, len(name.words))]
    out += [("e", " ".join(name.words[k:])) for k in range(1, len(name.words))]
    return out


def _key_prefixes(key: str) -> list[str]:
    """A file name key and every start of it followed by a separator (``book_files._prefixed``)."""
    from .book_files import _SEPARATORS

    out = [key]
    for i, ch in enumerate(key):
        if i and ch in _SEPARATORS and (base := key[:i].rstrip(" ")):
            out.append(base)
    return out


def attachment_targets(att_key: str, att_name: str, books: list, key_of, name_of) -> tuple[list, bool]:
    """The book files an attachment's name points at, and whether that was ONE name (the same name, or
    the longest it starts with). ``book_files.match_keys`` first; several longer names are kept (the caller takes
    them when they are one book: "X.zip" next to "X-ebookpoint.pdf" and its version "X-ebookpoint (1).pdf"). Else
    the cleaned names (``name_info``: shop, copy and quality tags cut, case, diacritics, separators): equal names or
    cores ("jan-kowalski-ogrody-zimowe.zip" next to "Jan Kowalski - Ogrody zimowe.epub")."""
    from .book_files import match_keys

    keys = match_keys(att_key, [key_of(b) for b in books])
    if keys:
        return [b for b in books if key_of(b) in keys], len(keys) == 1
    mine = name_info(att_name)
    if not _long_enough(mine.norm):
        return [], False
    found = [b for b in books if (n := name_of(b)).norm == mine.norm
             or (mine.core and n.core == mine.core and _long_enough(mine.core))]
    return found, False


def components(rows: list[Row]) -> dict[int, int]:
    """comic id -> the smallest comic id of its book (every row; a file alone is its own book)."""
    # one order whatever the input's (a dump_cache patch and a full pass must decide alike): by comic id, buckets
    # by their key
    rows = sorted(rows, key=lambda r: r.comic.id)
    union = _Union(rows)
    books = [r for r in rows if not r.attachment]
    by_folder: dict[str, list[Row]] = {}
    for r in rows:
        by_folder.setdefault(r.folder, []).append(r)
    # by name, within a folder: exact names, the same words, name prefixes and suffixes, first words
    for _, members in sorted(by_folder.items()):
        folder_books = [r for r in members if not r.attachment]
        if len(folder_books) > 1:
            blocks: dict[tuple, list[Row]] = {}
            for r in folder_books:
                for block in _name_blocks(r):
                    if block[1]:
                        blocks.setdefault(block, []).append(r)
            for block, members_of in sorted(blocks.items()):
                if block[0] in "ncsk":
                    _pairs(members_of, union, one_book)
            for r in folder_books:  # "Title" next to "Title - Author" / "Author - Title"
                for other in blocks.get(("p", r.name.norm), []) + blocks.get(("e", r.name.norm), []):
                    if other is not r and union.find(r.comic.id) != union.find(other.comic.id) and one_book(r, other):
                        union.join(r, other)
            for (kind, _), members_of in sorted(blocks.items()):
                if kind == "b" and 1 < len(members_of) <= MAX_BUCKET:
                    _pairs(members_of, union, one_book)
    # by metadata, any folder: a shared ISBN, a whole title of one among the titles of the other (``titles_meet``:
    # buckets by whole titles, never by the parts before a subtitle alone)
    meta: dict[tuple, list[Row]] = {}
    whole = {t for r in books for t in r.full}
    for r in books:
        for isbn in r.isbns:
            meta.setdefault(("i", isbn), []).append(r)
        for title in r.titles | r.full:
            if title in whole:
                meta.setdefault(("t", title), []).append(r)
    for _, members in sorted(meta.items()):
        if 1 < len(members) <= MAX_BUCKET:
            _pairs(members, union, lambda a, b: not apart(a, b) and _same_by_metadata(a, b))
    # attachments last, once the books are known: the book ``dump_attachments.book_for`` gives
    for _, members in sorted(by_folder.items()):
        folder_books = [r for r in members if not r.attachment]
        for r in members:
            if r.attachment and (book := _attachment_book(r, folder_books, union)) is not None \
                    and book.item.library_id == r.item.library_id:
                union.join(r, book)
    return {r.comic.id: union.find(r.comic.id) for r in rows}


def _attachment_book(att: Row, books: list[Row], union: _Union | None) -> Row | None:
    """The book file an attachment goes with (any file of its book: the caller wants the book): its name's targets
    when they are one book (one root of ``union``), else, for ONE name, its preferred format (``book_files._rank``,
    as older builds did); several books: none, no guessing."""
    from .book_files import _rank

    found, one_name = attachment_targets(att.key, att.comic.file_name, books, lambda b: b.key, lambda b: b.name)
    if not found:
        return None
    if union is not None and len({union.find(b.comic.id) for b in found}) == 1:
        return found[0]
    if one_name:
        return min(found, key=lambda b: (_rank(b.comic), b.comic.id))
    return None


def tokens(row: Row) -> tuple[frozenset[int], frozenset[int]]:
    """(own, probe): the buckets of ``components`` this file is in (hashed). ``own``: what others find it by (its
    name, core, words, key, first words, ISBNs, whole titles); ``probe``: what it looks for (the starts and ends of
    its name and key, the parts of its titles before a subtitle). Two files ``components`` joins share an own token,
    or one's probe token is the other's own token; a probe shared with a probe links nothing (every "The ..." of a
    folder shares "the")."""
    own = [("k", row.folder, row.key)]
    probe = [("k", row.folder, k) for k in _key_prefixes(row.key)[1:]]
    if row.attachment:  # its cleaned name and core meet the books' ("X.zip" / "X-ebookpoint.pdf")
        name = name_info(row.comic.file_name)
        own += [("w", row.folder, v) for v in (name.norm, name.core) if v]
    else:
        for kind, value in _name_blocks(row):
            if kind in "pe":
                probe.append(("w", row.folder, value))
            elif kind != "k":
                own.append(("w" if kind in "nc" else kind, row.folder, value))
        own += [("i", isbn) for isbn in row.isbns] + [("t", title) for title in row.full]
        probe += [("t", title) for title in row.titles - row.full]
    return frozenset(hash(t) for t in own), frozenset(hash(t) for t in probe)


def attachment_lead(db, comic: Comic, books: list[Comic]) -> Comic | None:
    """``dump_attachments.book_for``: the Dump book (of ``books``, its folder's) this attachment goes with: the lead
    (``dump_books.name_lead``) of the book its name points at, so the card, the destination, the carry on accept and
    the frame agree. Several books: None."""
    from sqlalchemy import select

    from ..models import Library
    from .book_files import _key, _rank, own_key
    from .dump_books import name_lead

    found, one_name = attachment_targets(own_key(comic.file_name), comic.file_name, books, lambda b: _key(b.file_name),
                                         lambda b: name_info(b.file_name))
    if not found:
        return None
    items = {i.comic_id: i for i in db.scalars(select(OrganizeItem).where(
        OrganizeItem.comic_id.in_([b.id for b in books])))} if books else {}
    kinds: dict = {}

    def kind_of(library_id):
        if library_id not in kinds:
            lib = db.get(Library, library_id)
            kinds[library_id] = lib.kind if lib is not None and not lib.is_dump else None
        return kinds[library_id]

    rows = rows_of([(items.get(b.id), b) for b in books], kind_of)
    by_id = {r.comic.id: r for r in rows}
    if rows and all(b.id in by_id for b in found):
        book_of = components(rows)
        roots = {book_of[b.id] for b in found}
        if len(roots) == 1:
            root = roots.pop()
            mine = [r for r in rows if book_of[r.comic.id] == root and not r.attachment]
            return name_lead(mine[0].comic, mine[0].item, [(r.comic, r.item) for r in mine[1:]])[0]
    if len(found) == 1:
        return found[0]
    if one_name:
        return min(found, key=lambda b: (_rank(b), b.id))
    return None


def rows_of(pairs, kind_of) -> list[Row]:
    out = []
    for item, comic in pairs:
        kind = eligible(item, comic, kind_of)
        if kind is not None:
            out.append(_row(item, comic, kind))
    return out


def merge(rows: list[Row], groups: dict[int, str]) -> dict[int, int]:
    """``groups`` (``dump_group_keys``' result) with the files of one book in one frame (changed in place); returns
    comic id -> book (the smallest comic id of the book's files) for every Books row."""
    from .dump_books import name_lead

    book_of = components(rows)
    by_book: dict[int, list[Row]] = {}
    for r in rows:
        by_book.setdefault(book_of[r.comic.id], []).append(r)
    if not any(len(v) > 1 for v in by_book.values()):
        return book_of
    sizes: dict[str, int] = {}
    attachments = {r.comic.id for r in rows if r.attachment}
    for cid, group in groups.items():
        if cid not in attachments:
            sizes[group] = sizes.get(group, 0) + 1
    for members in by_book.values():
        keys = {groups.get(r.comic.id) for r in members} - {None, ""}
        if len(keys) < 2:
            continue
        books = [r for r in members if not r.attachment] or members
        lead = name_lead(books[0].comic, books[0].item, [(r.comic, r.item) for r in books[1:]])[0]
        lead_key = groups.get(lead.id)
        key = max(sorted(keys), key=lambda k: (sizes.get(k, 0), k == lead_key))
        for r in members:
            groups[r.comic.id] = key
    return book_of


# --- the accept -----------------------------------------------------------------------------------------------------

def accept_order(db, items: list[OrganizeItem]) -> tuple[list[OrganizeItem], dict[int, int]]:
    """A frame (or any set) accepted together: per item id the comic id of the book's lead it joins after the lead's
    accept (``organizer.apply_item(with_book=...)``), and the items ordered so every book's lead goes first and the
    attachments after the books (they move along with theirs). Database only, nothing written."""
    from .dump_books import name_lead
    from .organizer import _library

    def kind_of(library_id):
        lib = _library(db, library_id)
        return lib.kind if lib is not None and not lib.is_dump else None

    rows = rows_of([(it, it.comic) for it in items if it.comic is not None and it.comic.library is not None
                    and it.comic.library.is_dump], kind_of)
    if len(rows) < 2:
        return items, {}
    book_of = components(rows)
    by_book: dict[int, list[Row]] = {}
    for r in rows:
        if not r.attachment:
            by_book.setdefault(book_of[r.comic.id], []).append(r)
    leads: dict[int, int] = {}
    lead_ids: set[int] = set()
    for members in by_book.values():
        if len(members) < 2:
            continue
        lead = name_lead(members[0].comic, members[0].item, [(r.comic, r.item) for r in members[1:]])[0]
        lead_ids.add(lead.id)
        for r in members:
            if r.comic.id != lead.id:
                leads[r.item.id] = lead.id
    attachments = {r.item.id for r in rows if r.attachment}
    position = {it.id: n for n, it in enumerate(items)}
    ordered = sorted(items, key=lambda it: (it.id in attachments, it.comic_id not in lead_ids, position[it.id]))
    return ordered, leads
