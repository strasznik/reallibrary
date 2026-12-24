"""Corrections review: authors, titles and cycles of books that today's reading of names finds wrong (``corrections``).

Two proposals per book at most, so that each can be decided alone:

* **the authors** (``creators``): a placeholder or a computer account, the title in the author's place (then the title
  goes with it), two people written as one, the family name first, a degree, people only the file name names;
* **the name** (``title``, ``series_name``, ``number``, ``edition``): what the book names tool would write today
  (``book_titles.target``: a slug, a junk title, a cycle in the title, the first volume that came before the others of
  its cycle) and a cycle's name and number left in the title.

Only library books, from what the database holds: the stored names, the file name, the library's authors, cached
catalogue answers. The metadata inside the files is not read again, so a stored value counts as what it said. Ticked by
itself (``sure``) only where the words say it; a guess from the shape of the file name is not even offered. A correction
goes to the other formats of the book that had the same authors or title. Applying locks nothing (a later, better source
may still fill the rest); a name taken back is locked, like in the book names tool (``book_titles.undo``)."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Author, AuthorAlias, BookAuthor, Comic
from . import book_titles, person_names
from .authors import author_key, name_words
from .book_authors import AUTO, book_names, clean_names
from .book_cycles import has_cycle, stand_in
from .book_readings import Seen, cut_author, cut_known_cycle, junk_title, no_names, real_part
from .books import clean_book_title, fold_words, parse_book_filename, read_slug
from .corrections import CHUNK, Fix, Kind, pause, register

NAME_FIELDS = ("title", "series_name", "number", "edition")

PLACEHOLDER = "The stored author names nobody"
SWAPPED = "Author and title changed places"
IN_NAME = "Only the file name names the author"
TWO = "Two people are written as one"
ORDER = "The family name stands first"
EXTRA = "The author field holds more than the name"
JUNK = "The title is one a program or a website put there"
CYCLE = "The title names a cycle and a volume"
NUMBER = "The volume of this cycle is known"
EDITION = "The title names the edition"
AUTHOR = "The title holds the author's name"
BETTER = "The title is the name of the file"


class _Others:
    """The people the library knows from other books than one (``book_authors.KnownPeople``, with one query for all)."""

    def __init__(self, db: Session):
        self.author_of = dict(db.execute(select(AuthorAlias.key, AuthorAlias.author_id)).all())
        self.decided = set(db.scalars(select(AuthorAlias.author_id).where(AuthorAlias.source != AUTO))) \
            | set(db.scalars(select(Author.id).where(Author.name_locked.is_(True))))
        self.books: Counter = Counter()
        self.of_book: dict[int, set[int]] = {}
        for comic_id, author_id, unsure in db.execute(
                select(BookAuthor.comic_id, BookAuthor.author_id, Comic.unsure_fields_json)
                .join(Comic, Comic.id == BookAuthor.comic_id)):
            if "creators" not in (unsure or ""):
                self.books[author_id] += 1
                self.of_book.setdefault(comic_id, set()).add(author_id)
        self.but: set[int] = set()

    def without(self, comic: Comic) -> "_Others":
        self.but = self.of_book.get(comic.id, set())
        return self

    def __contains__(self, key: str) -> bool:
        author = self.author_of.get(key) if key else None
        return author is not None and (author in self.decided or self.books[author] > (author in self.but))


def _authors(db: Session, comic: Comic, stem: str, known: _Others) -> tuple[list[str], str | None, str, bool] | None:
    """(authors, the title that goes with them or None, reason, sure) a book should have; None: its authors are fine."""
    stored = book_names(comic)
    named = parse_book_filename(stem, seen=Seen(known=known.without(comic)))
    clear = [] if named.get("unsure") else clean_names(db, named["authors"], publisher=comic.publisher_name)
    real = [n for n in stored if not person_names.no_person(n)]
    # one by one: a cleaned list is no list of family and given names to pair
    fixed = list(dict.fromkeys(clean for n in real for clean in clean_names(db, [n], publisher=comic.publisher_name)))
    if not fixed:
        return (clear, None, PLACEHOLDER if stored else IN_NAME, True) if stored or clear else None
    side, title = f" {fold_words(named['title'] or '')} ", comic.title or ""
    if clear and not {author_key(n) for n in fixed} & {author_key(n) for n in clear} \
            and all(f" {fold_words(n)} " in side and " " in n for n in real):
        # "Quiet Rooms - Mara Ellwood" stored as the title "Mara Ellwood" by "Quiet Rooms"
        if author_key(title) == author_key(clear[0]):
            return [title], real[0], SWAPPED, True
        return clear, named["title"] if fold_words(title) == fold_words(real[0]) else None, SWAPPED, True
    if clear and no_names(real, clear):
        return clear, None, IN_NAME, len(clear) <= len(real) + 1  # words that are no name stand in the author's place
    split = [part for n in fixed for part in person_names.two_people_in_name(n, stem)]
    if len(split) > len(real):
        return clean_names(db, ["; ".join(split)], publisher=comic.publisher_name), None, TWO, True
    if [name_words(n) for n in fixed] != [name_words(n) for n in stored]:
        order = [sorted(name_words(n)) for n in fixed] == [sorted(name_words(n)) for n in stored]
        return fixed, None, ORDER if order else EXTRA, True
    return None


def _name(db: Session, comic: Comic, stem: str, known: set[str], cycle: dict | None) -> tuple[dict, str, bool] | None:
    """({"title", "series_name", "number", "edition"}, reason, sure) a book should have; None: its name is fine."""
    now = {field: getattr(comic, field) for field in NAME_FIELDS}
    if read_slug(stem) is None and junk_title(comic.title, stem):
        title, edition = clean_book_title(real_part(comic.title, stem) or parse_book_filename(stem, known)["title"])
        # one word the file name does not know may still be right ("Dune" in "Arrakis part one.epub")
        new, reason, sure = now | {"title": title, "edition": comic.edition or edition}, JUNK, junk_title(comic.title, "")
        if not has_cycle(comic):
            new["series_name"] = title
    else:
        found = book_titles.target(db, comic, known, cycle)
        new = now if found is None else {"title": found["title"], "series_name": found["series"],
                                         "number": found["number"], "edition": found["edition"]}
        reason = CYCLE if new["series_name"] != now["series_name"] and new["number"] else \
            EDITION if clean_book_title(comic.title)[0] != comic.title else BETTER
        sure = found is None or found["source"] != "filename"
    if has_cycle(comic) or new["number"]:
        new = new | {"series_name": cut_author(new["series_name"] or "", book_names(comic)) or None}
    if (title := cut_author(new["title"] or "", book_names(comic))) != new["title"]:
        reason = AUTHOR
        if stand_in(new["series_name"], new["title"]):
            new = new | {"series_name": title}
        new = new | {"title": title}
    if new["number"] and not stand_in(new["series_name"], new["title"]):
        title = cut_known_cycle(new["title"] or "", new["series_name"], new["number"])
        if title != new["title"]:
            new, reason = new | {"title": title}, CYCLE
    changed = {field: value for field, value in new.items() if value != now[field]}
    if set(changed) == {"number"}:
        reason = NUMBER
    if all(fold_words(new[field] or "") == fold_words(now[field] or "") for field in changed) \
            or (set(changed) == {"series_name"} and not now["number"]):
        return None  # a full stop, a capital letter, a stand-in series: nothing to review
    return (changed, reason, sure) if new["title"] else None


def propose(db: Session) -> Iterator[Fix]:
    others, known = _Others(db), book_titles.known_authors(db)
    books = book_titles.library_candidates(db)
    cycles, _ = book_titles.cycles(db, books)
    declined = book_titles.declined(db)
    for i, comic in enumerate(books):
        if i % CHUNK == 0:
            pause(db)
        stem, label = book_titles.base_stem(comic.original_name or comic.file_name), comic.file_name
        with_title = False
        if (found := _authors(db, comic, stem, others)) is not None:
            authors, title, reason, sure = found
            old, new = {"creators": book_names(comic)}, {"creators": authors}
            if title and title != comic.title:
                with_title = True
                old, new = old | {"title": comic.title}, new | {"title": title}
            yield Fix("comic", comic.id, label, old, new, reason, sure)
        if not with_title and comic.id not in declined \
                and (name := _name(db, comic, stem, known, cycles.get(comic.id))) is not None:
            values, reason, sure = name
            yield Fix("comic", comic.id, label, {f: getattr(comic, f) for f in values}, values, reason, sure)


def current(db: Session, fix: Fix) -> dict:
    comic = db.get(Comic, fix.entity_id)
    return {f: book_names(comic) if f == "creators" else getattr(comic, f) for f in fix.old} if comic is not None else {}


def _write_authors(row: Comic, names: list[str]) -> None:
    """The authors of one file; their links follow after the run (``Comic.authors_dirty``)."""
    creators = json.loads(row.creators_json or "{}")
    creators = {role: people for role, people in creators.items() if role not in ("author", "writer")} \
        if isinstance(creators, dict) else {}
    row.creators_json = json.dumps(({"author": names} if names else {}) | creators, ensure_ascii=False)


def _write_number(comic: Comic, number: str | None) -> None:
    from .filename_parser import number_value

    comic.number, comic.number_value = number, number_value(number)
    comic.number_kind = "issue" if number else "none"


def apply(db: Session, fix: Fix) -> dict:
    """Writes the correction like the book editor and the book names tool do; the other formats follow."""
    from .book_files import children
    from .library import locked_fields

    comic, kept = db.get(Comic, fix.entity_id), {"comic_ids": [fix.entity_id], "authors": {}}
    if "creators" in fix.new:
        before = [author_key(n) for n in fix.old["creators"]]
        formats = [c for c in children(db, comic) if c.file_role == "format" and "creators" not in locked_fields(c)
                   and [author_key(n) for n in book_names(c)] == before]
        for row in (comic, *formats):
            kept["authors"][str(row.id)] = [row.creators_json, row.unsure_fields_json]
            _write_authors(row, fix.new["creators"])
        kept["comic_ids"] += [c.id for c in formats]
    if any(field in fix.new for field in NAME_FIELDS):
        want = {field: fix.new.get(field, getattr(comic, field)) for field in NAME_FIELDS}
        if "title" in fix.new and "series_name" not in fix.new and not has_cycle(comic):
            want["series_name"] = want["title"]  # the stand-in follows the title
        row = book_titles.rename(db, comic, {"title": want["title"], "series": want["series_name"], "number": want["number"],
                                             "edition": want["edition"], "source": "correction"},
                                 by="corrections", sidecar=False)
        if "number" in fix.new:
            _write_number(comic, fix.new["number"])
        if "edition" in fix.new:
            comic.edition = fix.new["edition"]
        kept["rename"] = row.id
        kept["comic_ids"] += [other[0] for other in json.loads(row.others_json or "[]")]
    return kept


def undo(db: Session, fix: Fix) -> None:
    kept, comic = fix.kept or {}, db.get(Comic, fix.entity_id)
    if kept.get("rename"):
        book_titles.undo(db, kept["rename"])
        if "number" in fix.old:
            _write_number(comic, fix.old["number"])
    for cid, (creators, unsure) in (kept.get("authors") or {}).items():
        row = db.get(Comic, int(cid))
        if row is not None and book_names(row) == fix.new["creators"]:
            row.creators_json = creators
            row.unsure_fields_json = unsure


register(Kind(
    key="book_names", label="Authors and titles of books",
    hint="Books whose file name or stored names today's rules read better: a title in the author's place, two people "
         "written as one, the family name first, “Unknown author”, a cycle and its volume left in the title.",
    propose=propose, apply=apply, undo=undo, current=current, order=30))
