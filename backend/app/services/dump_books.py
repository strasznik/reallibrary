"""0.64: in the Dump, the same book in another format or size (books only) belongs to the same series as in the
library. A Dump e-book that is a book the Books library already has, in another
format (or another quality of the same format), is proposed exactly as the library shows that book, and on accept it
joins the book instead of becoming a second book. Books only: comics and manga are unchanged.

When a Dump file is the library book (``match``):

* the same ISBN (``book_duplicates.same_isbn``: primary to primary or alternate), or
* the same folded title and the same author (``isbn_lookup.fold_title``, ``authors.author_key`` or the author entity
  of 0.56 part 1 through ``author_aliases``). The Dump side's author comes from the file (its metadata) or from its
  name: "Author - Title" or "Title - Author" counts even when the name alone does not look like a person's
  ("Zorvo - Ciche ogrody"). Nothing may say they are other editions (``book_duplicates.other_edition``: two
  different ISBNs, years more than one apart).

Never: a copy in another known language (one file = one language: a translation is another book; the language the
language job assumes for a file it could not read, ``language_source`` "default", is not known), an attachment, a
file the user sent to another library. The user's edits decide: a typed title or author is the Dump side's title
or author, and with either typed the ISBN alone no longer joins (a renamed file is a book of its own).

What it changes:

* the proposal (``adopt``, called by ``organizer.propose``): series (cycle) and volume, title, author(s), year,
  publisher and book type are the library book's, except fields the user edited;
* the destination (``destination``): the book's folder, named after the book's file with this file's type, so the
  formats sit together ("Zorvo - Ciche ogrody.epub" + ".pdf", the 0.29 name rule links them on a rescan too);
* the frame: ``organizer.existing_series`` answers the book's series ("Series in the library"), never a new series;
* on accept (``join``): another format of the book (``book_files.link``, locked, in the sidecar). 0.66 (the
  same book in the same format with another size is a quality version, not a duplicate): the same format joins as a
  0.59 quality version too, by default, while the format has room (``MAX_VERSIONS``); the user's untick on the card
  (``OWN_BOOK`` in the item's ``edited_json``, ``own_book`` of the item edit) keeps it a book of its own. The same
  bytes never get here (the Dump's duplicate gate).
"""

import functools
import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import FMT_ATTACHMENT, KIND_BOOK, ROLE_ATTACHMENT, Comic, Library, OrganizeItem

log = logging.getLogger(__name__)

FORMAT = "format"  # joins as another format of the book
VERSION = "version"  # the same format: a 0.59 quality version, when the user picks it
BY_ISBN = "isbn"
BY_TITLE = "title"
DEFAULT_LANGUAGE = "default"  # jobs._detect_language: the language assumed when the file did not tell
OWN_BOOK = "own_book"  # 0.66: marker in OrganizeItem.edited_json: the user unticked "joins as a quality version"


@dataclass
class BookMatch:
    book: Comic
    how: str  # BY_ISBN | BY_TITLE
    joins: str  # FORMAT | VERSION
    room: bool  # one more format (FORMAT) or version (VERSION) fits the book
    versions: int  # the book's files of this file's format family (VERSION), else 0


# --- the library's books, indexed by ISBN and folded title ------------------------------------------------------

_cache: dict[int, tuple[tuple, dict, dict]] = {}
_cache_lock = threading.Lock()


def _fingerprint(db: Session, library_id: int) -> tuple:
    count, top, newest = db.execute(select(func.count(Comic.id), func.max(Comic.id), func.max(Comic.updated_at))
                                    .where(Comic.library_id == library_id)).one()
    return count, top, str(newest)


def _index(db: Session, library_id: int) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    """(ISBN -> book ids, folded title -> book ids) of the library's books (their own rows), kept until a row of the
    library changes (count, newest id, newest change)."""
    import json

    from .isbn_lookup import fold_title

    stamp = _fingerprint(db, library_id)
    with _cache_lock:
        hit = _cache.get(library_id)
        if hit is not None and hit[0] == stamp:
            return hit[1], hit[2]
    by_isbn: dict[str, list[int]] = {}
    by_title: dict[str, list[int]] = {}
    rows = db.execute(select(Comic.id, Comic.title, Comic.isbn, Comic.isbn_alternates, Comic.file_name)
                      .where(Comic.library_id == library_id, Comic.book_id.is_(None), Comic.missing.is_(False),
                             Comic.trashed.is_(False), Comic.format != FMT_ATTACHMENT,
                             Comic.file_role != ROLE_ATTACHMENT).order_by(Comic.id))
    for cid, title, isbn, alts, _name in rows:
        try:
            more = [v for v in json.loads(alts or "[]") if isinstance(v, str)]
        except (ValueError, TypeError):
            more = []
        for value in {isbn, *more} - {None, ""}:
            by_isbn.setdefault(value, []).append(cid)
        if (folded := fold_title(title)):
            by_title.setdefault(folded, []).append(cid)
    with _cache_lock:
        _cache[library_id] = (stamp, by_isbn, by_title)
    return by_isbn, by_title


def forget() -> None:
    """Tests: drop the index."""
    with _cache_lock:
        _cache.clear()


def known_language(comic: Comic) -> bool:
    """A language read from the file, its name or the user; not the default the language job assumes for a file it
    could not tell (``language_source`` "default": a scan without text is "en" then)."""
    return bool(comic.language) and comic.language_source != DEFAULT_LANGUAGE


# --- the Dump side ------------------------------------------------------------------------------------------------

def _edited(item: OrganizeItem) -> set[str]:
    import json

    try:
        return set(json.loads(item.edited_json or "[]"))
    except ValueError:
        return set()


def _name_pairs(comic: Comic) -> list[tuple[str, str]]:
    """(title, author) read from the file name: "Author - Title" and "Title - Author" (both tried; the library's
    author decides which part is the person)."""
    from .books import file_stem, fix_mojibake

    stem = fix_mojibake(file_stem(comic.original_name or comic.file_name))
    parts = [p.strip() for p in stem.replace("_", " ").split(" - ") if p.strip()]
    if len(parts) < 2:
        return []
    return [(" - ".join(parts[1:]), parts[0]), (" - ".join(parts[:-1]), parts[-1])]


def dump_pairs(item: OrganizeItem, comic: Comic, edited: set[str] | None = None) -> list[tuple[str, str]]:
    """The (title, author) pairs the Dump file may be: its own title with its own authors, and what its name says.
    A title or author the user typed replaces the file's."""
    from .book_authors import book_names, split_names

    edited = _edited(item) if edited is None else edited
    from_name = _name_pairs(comic)
    # the file's own title goes with a name read from the file name too ("Author - Title (scan).pdf" titled "Title")
    pairs = [(comic.title or "", name) for name in book_names(comic)] + from_name \
        + [(comic.title or "", a) for _, a in from_name]
    if "title" in edited:
        pairs = [(item.title or "", a) for _, a in pairs]
    if "author" in edited:
        own = item.title if "title" in edited else comic.title
        titles = list(dict.fromkeys([own or "", *(t for t, _ in pairs)]))
        pairs = [(t, a) for t in titles for a in split_names(item.author)]
    out, seen = [], set()
    for t, a in pairs:
        if t.strip() and a.strip() and (t, a) not in seen:
            seen.add((t, a))
            out.append((t, a))
    return out


def _books_library(db: Session, item: OrganizeItem) -> Library | None:
    library = db.get(Library, item.library_id) if item.library_id else None
    return library if library is not None and library.kind == KIND_BOOK and not library.is_dump else None


def _eligible(db: Session, item: OrganizeItem | None, comic: Comic) -> Library | None:
    from .book_files import is_attachment_type

    if item is None or comic is None or comic.book_id is not None or comic.missing or comic.trashed:
        return None
    if comic.library is None or not comic.library.is_dump:
        return None
    if comic.format == FMT_ATTACHMENT or comic.file_role == ROLE_ATTACHMENT or is_attachment_type(comic.file_name):
        return None
    if (item.format or comic.format) != "book":
        return None
    return _books_library(db, item)


def _author_entities(db: Session, keys: set[str]) -> dict[str, int]:
    from ..models import AuthorAlias

    keys = {k for k in keys if k}
    if not keys:
        return {}
    return {key: aid for key, aid in db.execute(select(AuthorAlias.key, AuthorAlias.author_id)
                                                .where(AuthorAlias.key.in_(sorted(keys))))}


def _same_author(db: Session, wanted: str, book: Comic) -> bool:
    from .authors import author_key
    from .book_authors import book_names

    key = author_key(wanted)
    theirs = {author_key(n) for n in book_names(book)} - {""}
    if not key or not theirs:
        return False
    if key in theirs:
        return True
    ids = _author_entities(db, theirs | {key})
    return ids.get(key) is not None and ids.get(key) in {ids.get(k) for k in theirs}


def _room(db: Session, book: Comic, comic: Comic) -> tuple[str, bool, int]:
    from .book_versions import MAX_FORMATS, MAX_VERSIONS, by_family, family_of_ext, files_of

    families = by_family(files_of(db, book))
    fam = family_of_ext(comic.file_ext)
    if fam in families:
        return VERSION, len(families[fam]) < MAX_VERSIONS, len(families[fam])
    return FORMAT, len(families) < MAX_FORMATS, 0


def match(db: Session, item: OrganizeItem | None, comic: Comic) -> BookMatch | None:
    """The library book this Dump file is (another format or another quality of it), or None. Database only."""
    from .book_duplicates import other_edition, same_isbn
    from .isbn import alternates
    from .isbn_lookup import fold_title
    from .library import other_language

    library = _eligible(db, item, comic)
    if library is None:
        return None
    edited = _edited(item)
    by_isbn, by_title = _index(db, library.id)

    def usable(cid: int) -> Comic | None:
        book = db.get(Comic, cid)
        if book is None or book.id == comic.id or book.book_id is not None or book.missing or book.trashed:
            return None
        return None if other_language(book, comic) and known_language(book) and known_language(comic) else book

    hit: tuple[Comic, str] | None = None
    if not edited & {"title", "author"}:  # a typed title or author: the user's book, the ISBN alone does not join
        for cid in sorted({cid for v in {comic.isbn, *alternates(comic)} - {None, ""} for cid in by_isbn.get(v, [])}):
            if (book := usable(cid)) is not None and same_isbn(comic, book):
                hit = (book, BY_ISBN)
                break
    if hit is None:
        for title, author in dump_pairs(item, comic, edited):
            for cid in by_title.get(fold_title(title), []):
                book = usable(cid)
                if book is None or other_edition(comic, book) or not _same_author(db, author, book):
                    continue
                if hit is None or book.id < hit[0].id:
                    hit = (book, BY_TITLE)
    if hit is None:
        return None
    joins, room, versions = _room(db, hit[0], comic)
    return BookMatch(book=hit[0], how=hit[1], joins=joins, room=room, versions=versions)


# --- what the proposal, the card and the accept take from it ------------------------------------------------------

def book_values(db: Session, book: Comic) -> dict:
    """The library book as the proposal shows it."""
    from .book_authors import book_names, join_names

    series = book.series.name if book.series is not None else book.series_name
    return {"series": series, "number": book.number, "title": book.title, "year": book.year,
            "publisher": book.publisher_name, "author": join_names(book_names(book)) or None,
            "book_type": book.book_type}


def adopt(db: Session, item: OrganizeItem, comic: Comic, edited: set[str]) -> BookMatch | None:
    """``organizer.propose``: the library book's values on the proposal, except what the user edited (the frame
    AI's book type stays too: ``organizer.BOOK_TYPE_AI``)."""
    from .organizer import BOOK_TYPE_AI

    found = match(db, item, comic)
    if found is None:
        return None
    for key, value in book_values(db, found.book).items():
        if key in edited or value in (None, ""):
            continue
        if key == "book_type" and BOOK_TYPE_AI in edited:
            continue
        setattr(item, key, value)
    return found


def destination(db: Session, item: OrganizeItem, comic: Comic) -> Path | None:
    """The book's folder, the book's file name with this file's type."""
    found = match(db, item, comic)
    if found is None:
        return None
    return beside(db, found.book, comic)


def beside(db: Session, book: Comic, comic: Comic) -> Path:
    """Next to the library ``book``, named after the book's file with this file's type."""
    from .book_files import children
    from .books import file_stem

    # the book's very stem (``safe_file_name`` cut it at 120 characters for this format only)
    exts = [book.file_ext, *(c.file_ext for c in children(db, book) if c.file_role == "format")]
    return Path(book.path).parent / shared_name(file_stem(book.file_name), comic.file_ext, exts)


def planned_join(db: Session, item: OrganizeItem, comic: Comic, lead_id: int | None) -> Comic | None:
    """One book = one Dump frame: a frame accepted together files the book's lead first; another
    file of that book (``dump_book_frames.accept_order``) that ``match`` does not join by ISBN or title and author (one
    book by its name only) joins the lead's library book here: as another format, or as a quality version of its
    format unless the user unticked that (``OWN_BOOK``), while the book has room (``MAX_FORMATS`` / ``MAX_VERSIONS``).
    None: the lead did not make it into the library, or no room: the file stays a book of its own."""
    from .book_files import book_of

    if not lead_id or lead_id == comic.id or _eligible(db, item, comic) is None:
        return None
    lead = db.get(Comic, lead_id)
    if lead is None or lead.missing or lead.trashed or lead.library_id != item.library_id:
        return None
    book = book_of(db, lead) or lead
    if book.missing or book.trashed or book.book_id is not None:
        return None
    joins, room, _ = _room(db, book, comic)
    if not room or (joins == VERSION and OWN_BOOK in _edited(item)):
        return None
    return book


def existing(db: Session, item: OrganizeItem | None, comic: Comic) -> dict | None:
    """``organizer.existing_series`` of a Dump file that is a library book: the book's series ("Series in the
    library: Zagadkowe szkice (2025)"), never a new series."""
    from ..models import Series

    found = match(db, item, comic)
    if found is None or found.book.series_id is None:
        return None
    series = db.get(Series, found.book.series_id)
    if series is None:
        return None
    count = db.scalar(select(func.count(Comic.id)).where(
        Comic.series_id == series.id, Comic.missing.is_(False), Comic.trashed.is_(False), Comic.book_id.is_(None)))
    return {"id": series.id, "name": series.name, "year": series.year, "count": count or 0, "joins": True,
            "book": True}


def card(db: Session, item: OrganizeItem | None, comic: Comic) -> dict | None:
    """What the Dump card shows: "Joins the book: <title> (EPUB) as the PDF format"."""
    found = match(db, item, comic)
    if found is None:
        return None
    book = found.book
    return {"book_id": book.id, "title": book.title or book.series_name or book.file_name,
            "book_format": book.file_ext.lstrip(".").upper(), "format": comic.file_ext.lstrip(".").upper(),
            "joins": found.joins, "room": found.room, "how": found.how}


def version_hint(db: Session, item: OrganizeItem | None, comic: Comic) -> dict | None:
    """The 0.59 "Add as another quality version" box (``book_versions.dump_hint``'s shape) for a Dump file of the same
    format as the library book it is, found without waiting for the duplicate detection."""
    from .book_versions import family_of_ext

    found = match(db, item, comic)
    if found is None or found.joins != VERSION:
        return None
    book = found.book
    own = OWN_BOOK in _edited(item) if item is not None else False
    # 0.66: ``on_accept``: a plain accept joins it as a version (the default); ``own``: the user unticked that
    return {"book_id": book.id, "title": book.title or book.series_name or book.file_name,
            "family": family_of_ext(comic.file_ext), "format": comic.file_ext.lstrip(".").upper(),
            "versions": found.versions, "room": found.room, "on_accept": found.room and not own, "own": own}


def joins_on_accept(db: Session, item: OrganizeItem, comic: Comic) -> Comic | None:
    """Read before the move (the file still in the Dump): the book an accepted file joins, as another format, or
    (0.66) as another quality version of its format unless the user unticked it (``OWN_BOOK``)."""
    found = match(db, item, comic)
    if found is None or not found.room:
        return None
    if found.joins == VERSION and OWN_BOOK in _edited(item):
        return None
    return found.book


def join(db: Session, comic: Comic, book: Comic) -> bool:
    """After the accept's move: ``comic`` becomes another format of ``book`` (``book_files.link``: locked, in the
    sidecars). Language and authors the file lacks are the book's. False (logged) when it cannot: the book is gone,
    or it has 3 formats meanwhile; the file stays a book of its own."""
    from . import book_files

    if book.missing or book.trashed or book.book_id is not None:
        log.info("Accept of %s: the book %s is gone, kept as a book of its own", comic.file_name, book.id)
        return False
    if not known_language(comic) and known_language(book):
        comic.language, comic.language_source = book.language, book.language_source
    if comic.creators_json in (None, "", "{}") and book.creators_json:
        comic.creators_json = book.creators_json
    try:
        book_files.link(db, comic, book, book_files.ROLE_FORMAT)
    except ValueError as exc:
        log.info("Accept of %s: not joined to book %s: %s", comic.file_name, book.id, exc)
        return False
    from .book_versions import is_version

    if is_version(db, comic):  # 0.66: logged like the duplicate detection's links ("Unlink" undoes it)
        log.info("Accept of %s: joined book %s as a quality version", comic.file_name, book.id)
    return True


# --- 0.79: one name for the formats of one Dump book -------------------------------------------------------------

SHARED_NAME = ("title", "series", "number", "author", "year", "publisher")
_PDF = (".pdf",)
_EPUB = (".epub", ".kepub")


@functools.lru_cache(maxsize=50_000)
def _named(file_name: str) -> tuple[str | None, str | None]:
    """(title, ISBN) the file name gives (``books.parse_book_filename``); kept per name (the Dump's book
    frames read it for every Dump book on a grouping pass)."""
    from .books import file_stem, parse_book_filename

    named = parse_book_filename(file_stem(file_name))
    return named.get("title"), named.get("isbn")


@functools.lru_cache(maxsize=50_000)
def _titles_of(own: str | None, named: str | None) -> tuple[frozenset[str], frozenset[str]]:
    """(the titles folded with the parts before a subtitle, the whole titles folded) of these two titles."""
    import re

    from .isbn_lookup import fold_title

    out: set[str] = set()
    for title in (own, named):
        if title:
            out.add(fold_title(title))
            out.add(fold_title(re.split(r"\s*(?::|\s-\s|\s–\s| _ )\s*", title, maxsplit=1)[0]))
    full = {t for t in (fold_title(own), fold_title(named)) if len(t) >= 3}
    return frozenset(t for t in out if len(t) >= 3), frozenset(full)


def _fold_titles(comic: Comic) -> set[str]:
    """The book's title folded, and its part before a subtitle ("The Glass Harbour: the Life of ..." -> also "the glass
    harbour"); its title read from the file name too (an Anna's Archive name)."""
    return set(_titles_of(comic.title, _named(comic.file_name or "")[0])[0])


def _full_titles(comic: Comic) -> set[str]:
    """The book's whole titles folded (its own, the one its file name gives), without the cut before a subtitle."""
    return set(_titles_of(comic.title, _named(comic.file_name or "")[0])[1])


def titles_meet(mine: set[str], my_full: set[str], theirs: set[str], their_full: set[str]) -> bool:
    """Two books' titles are one: a whole title of one is a title (or the part before a subtitle) of the
    other. The parts before a subtitle alone never are ("Wiedźmin - Ostatnie życzenie" / "Wiedźmin - Miecz
    przeznaczenia": two books of one cycle)."""
    return bool(my_full & theirs or their_full & mine)


def _isbns(comic: Comic) -> set[str]:
    """The file's ISBN and the one in its name (Anna's Archive names carry the edition's ISBN)."""
    from .books import normalize_isbn

    found = {normalize_isbn(comic.isbn or ""), normalize_isbn(_named(comic.file_name or "")[1] or "")}
    return {i for i in found if i}


@functools.lru_cache(maxsize=50_000)
def _author_keys_of(creators_json: str | None) -> tuple[str, ...]:
    from types import SimpleNamespace

    from .authors import author_key
    from .book_authors import book_names
    from .books import people

    return tuple(k for k in (author_key(n) for n in people(book_names(SimpleNamespace(creators_json=creators_json))))
                 if k)


def _author_keys(comic: Comic) -> list[str]:
    return list(_author_keys_of(comic.creators_json))


def same_book_formats(comic: Comic, other: Comic) -> bool:
    """0.79 (e.g. an EPUB and a PDF from Anna's Archive, names differing in the md5 and metadata):
    two Dump files of other types that are one book, though their names differ: the same title (folded; or the part
    before a subtitle) AND either a shared ISBN (the file's or the name's) or the main author of one among the other's
    authors. A title is always needed (a box set shares an ISBN with its volumes); a whole title, never
    only the parts before a subtitle (``titles_meet``)."""
    if comic.file_ext == other.file_ext or not titles_meet(_fold_titles(comic), _full_titles(comic),
                                                           _fold_titles(other), _full_titles(other)):
        return False
    if _isbns(comic) & _isbns(other):
        return True
    mine, theirs = _author_keys(comic), _author_keys(other)
    return bool(mine and theirs and (mine[0] in theirs or theirs[0] in mine))


def format_siblings(db: Session, comic: Comic, item: OrganizeItem | None = None) \
        -> list[tuple[Comic, OrganizeItem | None]]:
    """The other formats of a Dump book: e-book files of the same name (any case; or a name
    ``dump_book_frames.same_name`` says is this book's) and another type in its folder, and (0.79) Dump books of another
    type with another name that ``same_book_formats`` says are this book; never an attachment (ZIP, MP3, ...), a trashed
    or missing file, a file already linked to a book, or a file of another known language."""
    import re

    from sqlalchemy import or_

    from .book_files import is_attachment_type
    from .books import file_stem

    if comic.id is None or not comic.path:
        return []
    folder, stem = Path(comic.path).parent, file_stem(comic.file_name).casefold()
    base = select(Comic, OrganizeItem).outerjoin(OrganizeItem, OrganizeItem.comic_id == Comic.id).where(
        Comic.library_id == comic.library_id, Comic.id != comic.id, Comic.format == "book", Comic.trashed.is_(False),
        Comic.missing.is_(False), Comic.book_id.is_(None), Comic.file_ext != comic.file_ext)
    rows = db.execute(base.where(Comic.path.like(str(folder).replace("%", "_") + "/%"))).all()
    out = [(c, it) for c, it in rows if Path(c.path).parent == folder and file_stem(c.file_name).casefold() == stem]
    # (the names are usually similar): a name of the folder that is this book's by the name rule
    # ("X-ebookpoint.pdf" / "X.epub", "X (1).pdf", diacritics; services/dump_book_frames.same_name)
    rest = [(c, it) for c, it in rows if Path(c.path).parent == folder and file_stem(c.file_name).casefold() != stem]
    if rest:
        from .dump_book_frames import same_by_name

        mine = item if item is not None else db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
        out += [(c, it) for c, it in rest if same_by_name(comic, mine, c, it)]
    # another name: candidates by the title's longest word or a shared ISBN (no pass over every Dump book)
    words = sorted(re.findall(r"\w{4,}", comic.title or ""), key=len, reverse=True)[:1]
    isbns = sorted(_isbns(comic))
    terms = [Comic.title.like(f"%{w}%") for w in words] + [Comic.isbn.in_(isbns)] if isbns else \
        [Comic.title.like(f"%{w}%") for w in words]
    terms += [Comic.file_name.like(f"%{i}%") for i in isbns]
    if terms:
        seen = {c.id for c, _ in out}
        for c, it in db.execute(base.where(or_(*terms)).limit(200)).all():
            if c.id not in seen and file_stem(c.file_name).casefold() != stem and same_book_formats(comic, c):
                seen.add(c.id)
                out.append((c, it))
    return [(c, it) for c, it in out if not is_attachment_type(c.file_name)
            and not (known_language(comic) and known_language(c) and comic.language != c.language)]


def _owner_named(comic: Comic, item: OrganizeItem | None) -> bool:
    from .library import locked_fields

    return bool({"title", "series"} & (_edited(item) if item is not None else set())) \
        or bool({"title", "series_name"} & locked_fields(comic))


def _casing_off(title: str | None) -> bool:
    """All lower case or all upper case ("ogrody zimowe", "OGRODY ZIMOWE"): worse than a mixed spelling."""
    letters = [ch for ch in title or "" if ch.isalpha()]
    return not letters or all(ch.islower() for ch in letters) or all(ch.isupper() for ch in letters)


def name_lead(comic: Comic, item: OrganizeItem | None,
              siblings: list[tuple[Comic, OrganizeItem | None]]) -> tuple[Comic, OrganizeItem | None]:
    """The format whose name the formats of one Dump book share (e.g. an EPUB and a PDF of one stem
    were "X. Y" and "X - y"): a name the user typed or locked (the latest edit), then the EPUB's own metadata title,
    then a spelling with real casing, then any other format before the PDF; ``book_files.PREFERRED`` breaks ties."""
    from .book_files import _rank

    def key(pair: tuple[Comic, OrganizeItem | None]):
        c, it = pair
        when = getattr(it, "updated_at", None)  # a stand-in proposal (organizer._as_library) has none
        stamp = when.timestamp() if when else 0.0
        return (not _owner_named(c, it), -stamp if _owner_named(c, it) else 0.0,
                not (c.file_ext in _EPUB and c.meta_source in ("epub", "opf") and bool(c.title)), _casing_off(c.title),
                c.file_ext in _PDF, _rank(c), c.id or 0)

    return min([(comic, item), *siblings], key=key)


def group_lead(db: Session, item: OrganizeItem | None, comic: Comic) -> tuple[Comic | None, OrganizeItem | None]:
    """The ``name_lead`` of this Dump book's formats (None, None: no other format, or not a Dump book)."""
    if comic.format != "book" or comic.book_id is not None or comic.library is None or not comic.library.is_dump:
        return None, None
    if item is not None and item.format and item.format != "book":
        return None, None
    siblings = format_siblings(db, comic, item)
    return name_lead(comic, item, siblings) if siblings else (None, None)


def _shop_name(stem: str) -> bool:
    """An Anna's Archive name ("Title -- Author -- ... -- Anna's Archive") or a shop slug: no name for a book's file."""
    from .books import _annas_archive, read_slug

    return _annas_archive(stem) is not None or read_slug(stem) is not None


def shared_name(stem: str, ext: str, exts: list[str]) -> str:
    """``stem`` + ``ext`` for one format of a book whose formats have the types ``exts``: the stem whole while the
    longest type still fits (``safe_move.file_name_limit``), else cut once for that longest type, so every format
    gets the very same stem (one format kept the whole name, the other was cut at 120)."""
    import re

    from .safe_move import SUFFIX_ROOM, file_name_limit, fit_name

    stem = re.sub(r'[/\\*?"<>|\x00-\x1f]', "", stem.replace(":", " -")).strip().rstrip(". ") or "_"
    longest = max([ext, *exts], key=lambda e: len(e.encode()))
    if len((stem + longest).encode()) > file_name_limit():
        stem = fit_name(stem, longest, limit=file_name_limit() - SUFFIX_ROOM)[:-len(longest)]
    return stem + ext


def group_stem(db: Session, item: OrganizeItem | None, comic: Comic) -> tuple[str, list[str]] | None:
    """(the stem every format of this Dump book gets on accept, the types of its formats); None: no other format.
    The ``name_lead``'s stem; an Anna's Archive or shop-slug name is no stem, the book's
    cleaned name is ("<Title>" or "<Cycle> NN - <Title>", ``book_file_names.stem_for``: the Tidy up's rule) from
    the lead's proposal (its file's values before it was proposed)."""
    from .book_file_names import stem_for
    from .books import file_stem

    if comic.format != "book" or comic.book_id is not None or comic.library is None or not comic.library.is_dump:
        return None
    if item is not None and item.format and item.format != "book":
        return None
    siblings = format_siblings(db, comic, item)
    if not siblings:
        return None
    lead, lead_item = name_lead(comic, item, siblings)
    stem = file_stem(lead.file_name)
    if _shop_name(stem):
        proposed = lead_item is not None and bool(lead_item.title or lead_item.series)
        title = (lead_item.title or lead_item.series) if proposed else lead.title
        series = lead_item.series if proposed else lead.series_name
        number = lead_item.number if proposed else lead.number
        if title and not _shop_name(title) and " -- " not in title:
            stem = stem_for(title, series, number)
    return stem, [c.file_ext for c in [comic, *(c for c, _ in siblings)]]


def group_file_name(db: Session, item: OrganizeItem, comic: Comic) -> str | None:
    """0.79: the destination file name of a Dump book with other formats (the same stem, or another name that
    ``same_book_formats`` says is this book): the group's stem (``group_stem``) with this file's type, so the formats
    sit together as one book on accept (as ``destination`` does for a library book), the lead too. None: its own
    name."""
    found = group_stem(db, item, comic)
    if found is None:
        return None
    name = shared_name(found[0], comic.file_ext, found[1])
    return None if name == comic.file_name else name


def share_format_name(db: Session, item: OrganizeItem, comic: Comic, edited: set[str]) -> bool:
    """0.79: ``organizer.propose`` of a Dump book: its title, cycle and volume are the ``name_lead``'s (the
    card and the destination folder agree for every format, and whichever format is accepted first names the book
    as the others do). Never a field the user edited on this file; never across known languages (one file = one
    language). True when something changed."""
    from .book_authors import book_names, join_names

    lead, lead_item = group_lead(db, item, comic)
    if lead is None or lead.id == comic.id:
        return False
    if match(db, item, comic) is not None:
        return False  # the Books library has this book: its values (``adopt``) win
    # the lead's proposal (its own: a lead never copies), else its file's values when it was not proposed yet
    proposed = lead_item is not None and bool(lead_item.title or lead_item.series)
    values = {"title": lead_item.title if proposed else lead.title,
              "series": lead_item.series if proposed else lead.series_name,
              "number": lead_item.number if proposed else lead.number,
              # the lead's authors (its main author first), shown and used for the folder
              "author": (lead_item.author if proposed and lead_item.author else None)
              or join_names(book_names(lead)) or None,
              "year": lead_item.year if proposed else lead.year,
              "publisher": (lead_item.publisher if proposed else None) or lead.publisher_name}
    changed = False
    for key in SHARED_NAME:
        if key in edited or values[key] in (None, ""):  # never empties a field (a number only one format has)
            continue
        if getattr(item, key) != values[key]:
            setattr(item, key, values[key])
            changed = True
    return changed


def repropose_format_siblings(db: Session, comic: Comic) -> None:
    """After the user named one format on its card: the other formats of the book follow (``share_format_name``)."""
    from .organizer import propose

    for other, other_item in format_siblings(db, comic):
        if other_item is not None and other_item.status in ("proposed", "error", "new"):
            propose(db, other)

