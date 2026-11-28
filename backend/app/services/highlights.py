"""0.56: highlights and notes per user and book: import (``highlight_parsers``), matching to library books, the list
on the book page and the account page, search and a Markdown export.

Matching a book of an export to a library book, strongest first: KOReader's document id (the sidecar's
``partial_md5_checksum``, the id the sync uses: ``kosync.find_comic``), the book's file name on the device (KOReader
exports name it), then the title and author (case, diacritics and punctuation folded; a subtitle after ":" and a
trailing "(... Edition)" may be left out; the author by ``authors.author_key`` when two books share a title). A
highlight of another format of a book goes to the book's own row. Nothing matches (or two books do): the highlights
are kept without a book, under the title the file gave, and the next import matches them again.

A re-import never doubles: one ``fingerprint`` per user and book (the matched book's id, else the folded title) and
folded text; a note edited on the device since updates the stored one."""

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

MAX_UPLOAD_CHARS = 20_000_000  # an export of a whole Kindle's clippings stays far below
SOURCES = ("koreader", "kindle")


def fold(text: str | None) -> str:
    text = unicodedata.normalize("NFKD", (text or "").casefold().replace("ł", "l"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


_EDITION = re.compile(r"\s*[(\[][^()\[\]]*(?:edition|wydanie|ausgabe|édition|edición|kindle)[^()\[\]]*[)\]]\s*$", re.I)


def title_keys(title: str | None) -> list[str]:
    """The folded title, without a trailing "(Polish Edition)" and without a subtitle after ":" / " - "."""
    title = (title or "").strip()
    keys = []
    for variant in (title, _EDITION.sub("", title)):
        for cut in (variant, re.split(r"\s*[:–—]\s+|\s+-\s+", variant, maxsplit=1)[0]):
            key = fold(cut)
            if key and key not in keys:
                keys.append(key)
    return keys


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


@dataclass
class Matcher:
    """The library's books, read once per import."""

    db: Session
    by_title: dict[str, list[Comic]] = field(default_factory=dict)
    by_file: dict[str, Comic] = field(default_factory=dict)
    loaded: bool = False

    def load(self):
        if self.loaded:
            return
        renamed: list[Comic] = []
        for comic in self.db.scalars(_book_rows(self.db)):
            self.by_file.setdefault(comic.file_name.casefold(), comic)
            if comic.original_name:
                renamed.append(comic)
            for key in title_keys(comic.title or comic.series_name):
                self.by_title.setdefault(key, []).append(comic)
        for comic in renamed:  # a file the app renamed, by the name a device still has (current names win)
            self.by_file.setdefault(PurePath(comic.original_name).name.casefold(), comic)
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
        if book.file_name and book.file_name.casefold() in self.by_file:
            return self._main(self.by_file[book.file_name.casefold()])
        for key in title_keys(book.title):
            found = {self._main(c): c for c in self.by_title.get(key, [])}
            if len(found) == 1:
                return next(iter(found))
            if len(found) > 1 and book.author:
                from .authors import author_key

                wanted = {author_key(a) for a in re.split(r"\s*(?:;|&| and | i )\s*", book.author) if a.strip()}
                wanted |= {author_key(book.author)}
                same = {cid for cid, c in found.items() if wanted & {author_key(a) for a in _authors_of(c)}}
                if len(same) == 1:
                    return next(iter(same))
            if found:
                return None  # two books of that title and no author to tell them apart
        return None


def fingerprint(comic_id: int | None, title: str, entry: hp.Entry) -> str:
    book = f"c{comic_id}" if comic_id else "t" + fold(_EDITION.sub("", title or ""))
    # the text decides; a note without a highlighted text: the note and where it was written
    body = fold(entry.text) or f"note:{fold(entry.note)}@{entry.location or entry.page or ''}"
    return hashlib.sha1(f"{book}\n{body}".encode()).hexdigest()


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
    """Reads an export and stores its highlights for the user. ``comic_id`` (the book page's import): the books of
    the file that match no other book go to this one when the file holds a single book; a file of several books
    (My Clippings) keeps its own matching. Raises ``highlight_parsers.ParseError`` for an unknown file."""
    books = hp.parse(file_name, text)
    matcher = Matcher(db)
    result = ImportResult(books=len(books))
    for book in books:
        target = matcher.match(book)
        if target is None and comic_id is not None and len(books) == 1:
            target = comic_id
        title = book.title or (book.file_name or "")
        (result.matched_books if target else result.unmatched_books).append(
            {"title": title, "author": book.author, "comic_id": target, "highlights": len(book.entries)})
        for entry in book.entries:
            fp = fingerprint(target, title, entry)
            row = db.scalar(select(Highlight).where(Highlight.user_id == user_id, Highlight.fingerprint == fp))
            if row is None and target:  # stored before without a book: now it has one
                loose = fingerprint(None, title, entry)
                row = db.scalar(select(Highlight).where(Highlight.user_id == user_id, Highlight.fingerprint == loose))
            if row is None:
                db.add(Highlight(user_id=user_id, comic_id=target, book_title=title[:512], book_author=book.author,
                                 text=entry.text, note=entry.note, chapter=entry.chapter, page=entry.page,
                                 location=entry.location, position=entry.position, created_at=entry.created_at,
                                 source=book.source, fingerprint=fp))
                db.flush()
                result.added += 1
                continue
            changed = False
            for attr, value in (("comic_id", target), ("fingerprint", fp), ("note", entry.note), ("chapter", entry.chapter),
                                ("page", entry.page), ("location", entry.location), ("position", entry.position),
                                ("created_at", entry.created_at)):
                if value is not None and getattr(row, attr) != value:
                    setattr(row, attr, value)
                    changed = True
            if changed:
                row.imported_at = utcnow()
                result.updated += 1
            else:
                result.unchanged += 1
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
