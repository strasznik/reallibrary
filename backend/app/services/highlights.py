"""0.56: highlights and notes per user and book: import (``highlight_parsers``), matching to library books, the list
on the book page and the account page, search and a Markdown export.

A file of one book imported on a book's page belongs to that book. Any other book of an export is looked for in the
library, strongest first: KOReader's document id (the sidecar's ``partial_md5_checksum``, the id the sync uses:
``kosync.find_comic``), the book's file name on the device (KOReader exports name it), the title (case, diacritics and
punctuation folded, a trailing "(... Edition)" left out), the title with the subtitle after ":" left out on one side
("Red Doors: A Novel" is "Red Doors", but not "Red Doors: The Key"). By name and title only a book whose author and
volume do not contradict: both sides name their people and nobody can be the same person (``book_authors.compat``), or
the part left out names another volume. A highlight of another format of a book goes to the book's own row. Nothing
matches (or two books do): the highlights are kept without a book, under the title the file gave, and the next import
matches them again.

A re-import never doubles (``_Kept``): a highlight is its book and its folded text, a short one ("memento mori") its
place as well; a note edited on the device since updates the stored one. A highlight that has a book stays with it;
only an import on another book's page moves it."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import PurePath
from dataclasses import dataclass, field
from sqlalchemy import Integer, cast, func, or_, select
from sqlalchemy.orm import Session, load_only

from ..models import FMT_ATTACHMENT, KIND_BOOK, Comic, Highlight, Library, utcnow
from . import highlight_parsers as hp
from . import person_names

MAX_UPLOAD_CHARS = 20_000_000  # an export of a whole Kindle's clippings stays far below
SOURCES = ("koreader", "kindle")


def fold(text: str | None) -> str:
    text = unicodedata.normalize("NFKD", (text or "").casefold().replace("ł", "l"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


_EDITION = re.compile(r"\s*[(\[][^()\[\]]*(?:edition|wydanie|ausgabe|édition|edición|kindle)[^()\[\]]*[)\]]\s*$", re.I)


_SUBTITLE = re.compile(r"\s*[:–—]\s+|\s+-\s+")


def title_forms(title: str | None) -> tuple[list[str], list[str]]:
    """The folded title, as written and without a trailing "(Polish Edition)"; the same without a subtitle after ":" or
    " - " (none: nothing to leave out)."""
    title = (title or "").strip()
    variants = (title, _EDITION.sub("", title))
    whole = [key for key in dict.fromkeys(map(fold, variants)) if key]
    cut = dict.fromkeys(fold(_SUBTITLE.split(v, maxsplit=1)[0]) for v in variants)
    return whole, [key for key in cut if key and key not in whole]


def _authors_of(comic: Comic) -> list[str]:
    try:
        creators = json.loads(comic.creators_json or "{}")
    except ValueError:
        return []
    return [n for role in ("author", "writer") for n in creators.get(role) or [] if isinstance(n, str)]


def _book_rows(db: Session):
    """Books every user may read: e-book libraries that are on, not the Dump; not missing, trashed, attachments."""
    libs = select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False), Library.enabled.is_not(False))
    return (select(Comic).options(load_only(Comic.id, Comic.title, Comic.file_name, Comic.creators_json, Comic.book_id,
                                            Comic.series_name, Comic.original_name))
            .where(Comic.library_id.in_(libs), Comic.missing.is_(False), Comic.trashed.is_(False),
                   Comic.format != FMT_ATTACHMENT))


_PEOPLE = re.compile(r"\s*(?:;|&| and | i )\s*")


def _people(names) -> list[str]:
    return [name for name in names if name.strip() and not person_names.no_person(name)]


def _one_author(written: str | None, names: list[str]) -> bool | None:
    """Does the export's author line name one of a book's authors? None: one side names nobody, or the two are written in
    two alphabets."""
    from .authors import author_key
    from .book_authors import compat
    from .book_identity import authors_meet

    def latin(name: str) -> bool:
        return bool(re.search("[a-z]", fold(name)))

    pairs = [(a, b) for a in _people({written or "", *_PEOPLE.split(written or "")}) for b in _people(names)
             if latin(a) == latin(b)]
    if not pairs:
        return None
    return any(compat(a, b) or authors_meet([author_key(a)], [author_key(b)]) for a, b in pairs)


def _volumes(title: str | None) -> set[float]:
    """The volumes a title names: "Red Doors, vol. 2", "Red Doors: 2"."""
    from .isbn_pages import volume_numbers

    rest = _SUBTITLE.split(title or "", maxsplit=1)[1:]
    lone = re.match(r"\s*(\d{1,3})\b", rest[0]) if rest else None
    return {float(n) for n in volume_numbers(title)} | ({float(lone[1])} if lone else set())


@dataclass
class Matcher:
    """The library's books, read once per import."""

    db: Session
    by_title: dict[str, list[Comic]] = field(default_factory=dict)
    by_cut_title: dict[str, list[Comic]] = field(default_factory=dict)  # without the subtitle
    by_file: dict[str, list[Comic]] = field(default_factory=dict)
    by_id: dict[int, Comic] = field(default_factory=dict)
    loaded: bool = False

    def load(self):
        if self.loaded:
            return
        renamed: dict[str, list[Comic]] = {}
        for comic in self.db.scalars(_book_rows(self.db)):
            self.by_id[comic.id] = comic
            self.by_file.setdefault(comic.file_name.casefold(), []).append(comic)
            if comic.original_name:
                renamed.setdefault(PurePath(comic.original_name).name.casefold(), []).append(comic)
            whole, cut = title_forms(comic.title or comic.series_name)
            for keys, index in ((whole, self.by_title), (cut, self.by_cut_title)):
                for key in keys:
                    index.setdefault(key, []).append(comic)
        self.by_file = renamed | self.by_file  # a file the app renamed, by the name a device still has (current names win)
        self.loaded = True

    def _main(self, comic: Comic | None) -> int | None:
        if comic is None:
            return None
        return comic.book_id or comic.id

    def match(self, book: hp.Book) -> int | None:
        if book.partial_md5 and re.fullmatch(r"[0-9a-f]{32}", book.partial_md5):
            from .kosync import find_comic

            hit = find_comic(self.db, book.partial_md5)
            if hit is not None and hit.format != FMT_ATTACHMENT:
                return self._main(hit)
        self.load()
        named = self._fitting(book, self.by_file.get((book.file_name or "").casefold(), []))
        if len(named) == 1:
            return named[0]
        whole, cut = title_forms(book.title)
        same = [c for key in whole for c in self.by_title.get(key, [])]
        shorter = [c for keys, index in ((whole, self.by_cut_title), (cut, self.by_title)) for key in keys
                   for c in index.get(key, [])]
        found = self._fitting(book, same) or self._fitting(book, shorter, volumes=True)
        return found[0] if len(found) == 1 else None  # two books and nothing to tell them apart: none

    def _fitting(self, book: hp.Book, files: list[Comic], *, volumes: bool = False) -> list[int]:
        """The books of these files that can be the export's: those of its author, else those of an unknown one."""
        from .filename_parser import number_value

        said = _volumes(book.title) if volumes else set()
        known: list[int] = []
        unknown: list[int] = []
        books: dict[int, list[Comic]] = {}
        for comic in files:
            books.setdefault(self._main(comic), []).append(comic)
        for book_id, rows in books.items():
            rows += [self.by_id[book_id]] if book_id in self.by_id else []
            agrees = _one_author(book.author, [name for c in rows for name in _authors_of(c)])
            own = {number_value(c.number) for c in rows} - {None} | {n for c in rows for n in _volumes(c.title)}
            if agrees is False or said and own and not said & own:
                continue
            (known if agrees else unknown).append(book_id)
        return known or unknown


# --- one highlight ----------------------------------------------------------------------------------------------------

SHORT = 40  # characters of folded text two places of a book may have in common


def _title_key(title: str | None) -> str:
    return fold(_EDITION.sub("", title or ""))


def _body(entry) -> str:
    # the text decides; a note without a highlighted text: the note and where it was written
    return fold(entry.text) or f"note:{fold(entry.note)}@{entry.location or entry.page or ''}"


def signed_by_reader(row: Highlight) -> bool:
    """A clipping an e-reader syncs (services/crosspoint.py) is found again by that reader's id of it: its fingerprint
    never changes."""
    return row.source == "crosspoint"


def fingerprint(comic_id: int | None, title: str, entry) -> str:
    """``entry``: of an export, or a stored ``Highlight``."""
    book = f"c{comic_id}" if comic_id else "t" + _title_key(title)
    body = _body(entry)
    if entry.text and len(body) < SHORT and (place := entry.location or entry.position):
        body += f"@{place}"
    return hashlib.sha1(f"{book}\n{body}".encode()).hexdigest()


class _Kept:
    """The highlights a user has, by their text: which of them is this one of an export?"""

    def __init__(self, db: Session, user_id: int) -> None:
        self.rows: dict[str, list[Highlight]] = {}
        self.new: list[Highlight] = []
        for row in db.scalars(select(Highlight).where(Highlight.user_id == user_id).order_by(Highlight.id)):
            self._put(row)

    def _put(self, row: Highlight) -> None:
        self.rows.setdefault(_body(row), []).append(row)

    def add(self, row: Highlight) -> None:
        self._put(row)
        self.new.append(row)

    def find(self, book: hp.Book, title: str, entry: hp.Entry, target: int | None) -> Highlight | None:
        """The book's own first, then one without a book under the same title, then one of the same title and author that
        another book has."""
        body = _body(entry)
        short = len(body) < SHORT
        best = None
        for row in self.rows.get(body, ()):
            if row.comic_id is None or row.comic_id != target:
                if _title_key(row.book_title) != _title_key(title) or row.comic_id and row.book_author != book.author:
                    continue
            place = _same_place(row, entry)
            if place is False and short:
                continue
            rank = (row.comic_id == target, row.comic_id is None, bool(place))
            if best is None or rank > best[0]:
                best = rank, row
        return best and best[1]


def _same_place(row: Highlight, entry: hp.Entry) -> bool | None:
    """None: one of the two does not say its place, or they come from two kinds of device."""
    if row.location and entry.location:
        return row.location.split("-")[0] == entry.location.split("-")[0]
    return row.position == entry.position if row.position and entry.position else None


@dataclass
class ImportResult:
    books: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    matched_books: list[dict] = field(default_factory=list)
    unmatched_books: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"books": self.books, "added": self.added, "updated": self.updated, "unchanged": self.unchanged,
                "matched": self.matched_books, "unmatched": self.unmatched_books}


def import_text(db: Session, user_id: int, file_name: str, text: str, comic_id: int | None = None) -> ImportResult:
    """Reads an export and stores its highlights for the user. ``comic_id`` (the book page's import): a file of one book
    is that book's; a file of several books (My Clippings) keeps its own matching. Everything is read and compared
    first and written at the end, in one short transaction. Raises ``highlight_parsers.ParseError`` for an unknown
    file."""
    books = hp.parse(file_name, text)
    here = comic_id if len(books) == 1 else None
    matcher = Matcher(db)
    targets = [here or matcher.match(book) for book in books]
    kept = _Kept(db, user_id)
    result = ImportResult(books=len(books))
    for book, target in zip(books, targets, strict=True):
        title = (book.title or book.file_name or "")[:512]
        homes = set()
        for entry in book.entries:
            row = kept.find(book, title, entry, target)
            if row is None:
                kept.add(Highlight(user_id=user_id, comic_id=target, book_title=title, book_author=book.author,
                                   text=entry.text, note=entry.note, chapter=entry.chapter, page=entry.page,
                                   location=entry.location, position=entry.position, created_at=entry.created_at,
                                   source=book.source, fingerprint=fingerprint(target, title, entry)))
                result.added += 1
                continue
            changed = False
            for attr, value in (("comic_id", here or row.comic_id or target), ("note", entry.note),
                                ("chapter", entry.chapter), ("page", entry.page), ("location", entry.location),
                                ("position", entry.position), ("created_at", entry.created_at)):
                if value is not None and getattr(row, attr) != value:
                    setattr(row, attr, value)
                    changed = True
            if changed:
                if not signed_by_reader(row):
                    row.fingerprint = fingerprint(row.comic_id, row.book_title, row)
                row.imported_at = utcnow()
                result.updated += 1
            else:
                result.unchanged += 1
            homes.add(row.comic_id)
        home = target or (homes.pop() if len(homes) == 1 else None)
        (result.matched_books if home else result.unmatched_books).append(
            {"title": title, "author": book.author, "comic_id": home, "highlights": len(book.entries)})
    db.add_all(kept.new)
    db.commit()
    return result


def _visible_comics(db: Session):
    """Comic ids a user may see highlights of (the book still readable by all); highlights without a book too."""
    libs = select(Library.id).where(Library.is_dump.is_(False), Library.enabled.is_not(False))
    return select(Comic.id).where(Comic.library_id.in_(libs), Comic.trashed.is_(False))


def query(db: Session, user_id: int, *, comic_id: int | None = None, q: str = "", unmatched: bool = False):
    stmt = select(Highlight).where(Highlight.user_id == user_id)
    if comic_id is not None:
        stmt = stmt.where(Highlight.comic_id == comic_id)
    elif unmatched:
        stmt = stmt.where(Highlight.comic_id.is_(None))
    stmt = stmt.where(or_(Highlight.comic_id.is_(None), Highlight.comic_id.in_(_visible_comics(db))))
    words = [w for w in (q or "").split() if w][:8]
    for word in words:
        like = f"%{word.replace('%', '').replace('_', '')}%"
        stmt = stmt.where(or_(Highlight.text.ilike(like), Highlight.note.ilike(like), Highlight.book_title.ilike(like),
                              Highlight.chapter.ilike(like)))
    return stmt


def _order(stmt):
    # by book, then where in the book (a page number, else the start of a Kindle location range), then when
    page = func.coalesce(cast(Highlight.page, Integer), 0)
    loc = func.coalesce(cast(func.substr(Highlight.location, 1, func.instr(Highlight.location + "-", "-") - 1), Integer), 0)
    return stmt.order_by(Highlight.comic_id.is_(None), Highlight.comic_id, Highlight.book_title, page, loc,
                         Highlight.created_at, Highlight.id)


def listing(db: Session, user_id: int, *, comic_id: int | None = None, q: str = "", unmatched: bool = False,
            limit: int = 200, offset: int = 0) -> dict:
    stmt = query(db, user_id, comic_id=comic_id, q=q, unmatched=unmatched)
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = list(db.scalars(_order(stmt).limit(limit).offset(offset)))
    titles = _titles(db, {h.comic_id for h in rows if h.comic_id})
    return {"total": total, "items": [as_dict(h, titles) for h in rows]}


def _titles(db: Session, ids: set[int]) -> dict[int, str]:
    if not ids:
        return {}
    return {c.id: (c.title or c.series_name or c.file_name) for c in
            db.scalars(select(Comic).options(load_only(Comic.id, Comic.title, Comic.series_name, Comic.file_name))
                       .where(Comic.id.in_(ids)))}


def as_dict(h: Highlight, titles: dict[int, str] | None = None) -> dict:
    return {"id": h.id, "comic_id": h.comic_id, "book_title": (titles or {}).get(h.comic_id or 0) or h.book_title,
            "book_author": h.book_author, "text": h.text, "note": h.note, "chapter": h.chapter, "page": h.page,
            "location": h.location, "created_at": h.created_at.isoformat() + "Z" if h.created_at else None,
            "imported_at": h.imported_at.isoformat() + "Z" if h.imported_at else None, "source": h.source}


def _quote(text: str) -> str:
    return "\n".join("> " + line if line.strip() else ">" for line in text.strip().split("\n"))


def export_markdown(db: Session, user_id: int, *, comic_id: int | None = None, q: str = "") -> str:
    """One Markdown file: a "# Title" per book (with its author), each highlight as a quote, its note below, then
    page / location / chapter / date in one line."""
    rows = list(db.scalars(_order(query(db, user_id, comic_id=comic_id, q=q))))
    titles = _titles(db, {h.comic_id for h in rows if h.comic_id})
    out: list[str] = []
    book_key = None
    for h in rows:
        key = (h.comic_id, h.book_title if not h.comic_id else "")
        if key != book_key:
            book_key = key
            if out:
                out.append("")
            out.append(f"# {titles.get(h.comic_id or 0) or h.book_title or 'Unknown book'}")
            if h.book_author:
                out.append(f"*{h.book_author}*")
            out.append("")
        if h.text:
            out.append(_quote(h.text))
        if h.note:
            out.append("")
            out.append(f"**Note:** {h.note.strip()}")
        where = [x for x in (
            f"page {h.page}" if h.page else "", f"location {h.location}" if h.location else "", h.chapter or "",
            h.created_at.strftime("%Y-%m-%d %H:%M UTC") if h.created_at else "", h.source) if x]
        out.append("")
        out.append(f"<sub>{' · '.join(where)}</sub>")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def delete(db: Session, user_id: int, highlight_id: int) -> bool:
    row = db.get(Highlight, highlight_id)
    if row is None or row.user_id != user_id:
        return False
    db.delete(row)
    db.commit()
    return True


def count_for(db: Session, user_id: int, comic_id: int) -> int:
    return db.scalar(select(func.count(Highlight.id)).where(Highlight.user_id == user_id,
                                                            Highlight.comic_id == comic_id)) or 0
