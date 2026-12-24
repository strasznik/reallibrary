"""Corrections of how the library's books hang together (services/corrections.py), judged by today's rules
(services/book_identity.py) from what the database keeps. Four lists, nothing ticked: seen from here a wrong link and
two editions of one book look much alike, so the user decides each.

* ``book_apart``: another format or a quality version that looks like another book than the one it is part of: another
  volume, or neither its title nor its name is the book's. It becomes a book of its own, or part of the one book it does
  look like.
* ``book_together``: one book kept as two (or more). Their files share an ISBN, the title and the author, the name, or
  the volume of a cycle, and nothing says that they are two editions, volumes or languages. The others become formats or
  quality versions of the one that has the most to lose (``_best``), as many as one book may have.
* ``cycle_together``: one cycle in two series of one name (a letter apart counts as one): an author in common, and no
  volume that is another book in each. The smaller one is merged into the other (``series_merge.merge``).
* ``series_universe``: a series without a universe whose name says one (``book_universes.namer``).

What the user decided is not proposed again: a file they took out of a book (``book_files.LOCK``), one they joined to a
book on the second list, a series they renamed or split, a merge they undid. Nothing here touches a file or the trash;
"Tidy up folders" later puts the files of a book together, as after a link made by hand.

A link is written as the page shows it, "Title (#id)"; only the id decides whether it is still so.
"""

from __future__ import annotations

import itertools
import json
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..models import (
    FMT_ATTACHMENT,
    FMT_BOOK,
    KIND_BOOK,
    ROLE_ATTACHMENT,
    ROLE_FORMAT,
    Comic,
    Correction,
    Library,
    Series,
    SeriesMerge,
)
from . import book_files, corrections, dump_books, series_rules
from .book_identity import (
    arrived_as,
    authors_meet,
    other_edition,
    other_volume,
    place_of,
    strangers,
)
from .book_versions import check_room, files_of
from .library import cleanup_empty_series, locked_fields

VOLUME = "It is another volume"
NAMES = "Neither its title nor its file name is the book's"
SAME_ISBN = "Both have the same ISBN"
SAME_TITLE = "Both have the same title and author"
SAME_NAME = "Their files have the same name"
SAME_VOLUME = "Both are the same volume of one cycle"
ONE_CYCLE = "They have one name and an author in common, and no volume is another book in each"
IN_NAME = "The name of the series says it"
BOOK_GONE = "The other book is gone, or part of another one by now"
MANY = 120  # books that share a title: so many say nothing ("Untitled")
SHOWN = 3  # titles named of a series that would be merged

_ID = re.compile(r"\(#(\d+)\)$")


def _said(name: str | None, row_id: int) -> str:
    return f"{(name or '').strip()[:200]} (#{row_id})"


def _id_in(value: str | None) -> int | None:
    m = _ID.search(value or "")
    return int(m.group(1)) if m else None


def _name(comic: Comic) -> str:
    return comic.title or comic.original_name or comic.file_name


# --- the books --------------------------------------------------------------------------------------------------------

@dataclass(eq=False)
class _Book:
    """A book of the library: its own row, all its files (attachments left out) and what they say together."""

    main: Comic
    files: list[Comic]
    titles: frozenset[str]
    full: frozenset[str]
    authors: tuple[str, ...]
    isbns: frozenset[str]
    names: frozenset[str]
    decided: bool  # the user took it out of a book

    def marks(self) -> Iterator[tuple]:
        """What a book that is the same one has in common with it."""
        for kind, values in (("title", self.titles | self.full), ("isbn", self.isbns), ("name", self.names)):
            yield from ((kind, value) for value in values)
        if self.main.number_value is not None and self.main.series is not None:
            yield "volume", _cycle(self.main.series), self.main.number_value


def _names_of(file: Comic) -> list[str]:
    """The names that speak for a file. One linked to a book got its present name from the book: only the name it came
    with is its own."""
    came = file.original_name or file.file_name
    return [came] if file.book_id is not None else [came, file.file_name]


def _book(main: Comic, formats: list[Comic] = ()) -> _Book:
    files = [main, *formats]
    titles = [dump_books._file_titles(f.title, name, f.creators_json) for f in files for name in _names_of(f)]
    names = (dump_books._name_key(name) for f in files for name in _names_of(f))
    return _Book(main, files, frozenset().union(*(t for t, _ in titles)), frozenset().union(*(f for _, f in titles)),
                 tuple(dict.fromkeys(k for f in files for k in dump_books._author_keys(f))),
                 frozenset(f.isbn for f in files if f.isbn), frozenset(k for k in names if k),
                 main.book_id is None and not formats and book_files.LOCK in locked_fields(main))


def _books(db: Session) -> list[_Book]:
    formats, mains = defaultdict(list), []
    rows = select(Comic).join(Library, Library.id == Comic.library_id).where(
        Library.kind == KIND_BOOK, Library.is_dump.is_(False), Comic.format != FMT_ATTACHMENT,
        Comic.file_role != ROLE_ATTACHMENT, Comic.missing.is_(False), Comic.trashed.is_(False))
    for row in db.scalars(rows.order_by(Comic.id).options(selectinload(Comic.series))):
        if row.book_id is not None:
            formats[row.book_id].append(row)
        elif row.format == FMT_BOOK:
            mains.append(row)
    return [_book(row, formats[row.id]) for row in mains]


def _near(books: list[_Book]) -> dict[tuple, list[int]]:
    near = defaultdict(list)
    for n, book in enumerate(books):
        for key in set(book.marks()):
            near[key].append(n)
    return {key: ids for key, ids in near.items() if len(ids) <= MANY}


def _cycle(series: Series) -> str:
    from .series_merge import base_key

    return base_key(series.key)


def _one_book(a: _Book, b: _Book) -> str | None:
    """Why two books of the library are one; None when they are not, or when something keeps them apart."""
    if a.main.library_id != b.main.library_id or a.decided or b.decided \
            or dump_books.languages_differ(a.main, b.main, one_name=True):
        return None
    mine, theirs = a.main.number_value, b.main.number_value
    if mine is not None and theirs is not None and mine != theirs or other_volume(
            *(place_of(book.main, also=tuple(book.files[1:])) for book in (a, b))):
        return None
    titles = dump_books.titles_meet(a.titles, a.full, b.titles, b.full)
    people = authors_meet(a.authors, b.authors)
    if a.isbns & b.isbns and (titles or people):
        return SAME_ISBN
    if people and mine is not None and a.main.series is not None and b.main.series is not None \
            and _cycle(a.main.series) == _cycle(b.main.series):
        return SAME_VOLUME
    if all(other_edition(x, y) for x in a.files for y in b.files):
        return None
    if titles and people:
        return SAME_TITLE
    if a.names & b.names and not strangers(a.authors, b.authors, arrived_as(a.main).words + arrived_as(b.main).words):
        return SAME_NAME
    return None


def _room_for(held: list[Comic], more: list[Comic]) -> str | None:
    """Why ``more`` files do not fit into a book that holds ``held``; None: they do."""
    held = list(held)
    for file in more:
        try:
            check_room(held, file.file_ext)
        except ValueError as exc:
            return str(exc)
        held.append(file)
    return None


# --- another book than the one it is part of --------------------------------------------------------------------------

def _apart(db: Session) -> Iterator[corrections.Fix]:
    books = _books(db)
    near, joined = _near(books), _joined_here(db)
    for book in books:
        for file in book.files[1:]:
            reason = _odd(book, file) if file.id not in joined else None
            if reason is None:
                continue
            alone = _book(file)
            fits = [other for n in sorted({n for key in alone.marks() for n in near.get(key, ())})
                    if (other := books[n]) is not book and _one_book(alone, other)
                    and _room_for(other.files, [file]) is None]
            right = _said(fits[0].main.title, fits[0].main.id) if len(fits) == 1 else None
            old = _said(book.main.title, book.main.id)
            yield corrections.Fix("comic", file.id, file.original_name or file.file_name, {"part_of": old},
                                  {"part_of": right}, reason, sure=False)


def _joined_here(db: Session) -> set[int]:
    """The files the user joined to a book on the second list: that they are that book is their word."""
    files: set[int] = set()
    for comic_id, undo in db.execute(select(Correction.entity_id, Correction.undo_json).where(
            Correction.kind == "book_together", Correction.status == corrections.APPLIED)):
        files |= {comic_id, *((json.loads(undo or "{}").get("kept") or {}).get("children") or ())}
    return files


def _odd(book: _Book, file: Comic) -> str | None:
    """Why ``file`` looks like another book than the one it is part of."""
    from .dump_book_frames import name_info, same_name

    own = tuple(name_info(name) for name in _names_of(file))
    place, main = replace(place_of(file), names=own), place_of(book.main)
    # next to a book without a number only the file's name can say that it is a volume of it
    if place.volume is not None and (main.volume is not None or any(n.volume is not None for n in own)) \
            and other_volume(place, main):
        return VOLUME
    alone, rest = _book(file), _book(book.main, [f for f in book.files[1:] if f is not file])
    if alone.isbns & rest.isbns or alone.names & rest.names \
            or dump_books.titles_meet(alone.titles, alone.full, rest.titles, rest.full):
        return None
    people = {*alone.authors, *rest.authors}
    return None if any(same_name(a, name_info(b), people) for f in rest.files for b in _names_of(f) for a in own) \
        else NAMES


# --- one book kept as two ---------------------------------------------------------------------------------------------

def _together(db: Session) -> Iterator[corrections.Fix]:
    books = _books(db)
    same = {}
    for a, b in {pair for ids in _near(books).values() for pair in itertools.combinations(ids, 2)}:
        if why := _one_book(books[a], books[b]):
            same[a, b] = same[b, a] = why
    like = defaultdict(list)
    for a, b in sorted(same):
        like[a].append(b)
    for group in _groups(like):
        at = _best(books, group)
        main, held = books[at], list(books[at].files)
        for n in like[at]:  # one that is only like another of the group comes with the next list
            if _room_for(held, books[n].files) is None:
                held += books[n].files
                row = books[n].main
                yield corrections.Fix("comic", row.id, _name(row), {"part_of": None},
                                      {"part_of": _said(main.main.title, main.main.id)}, same[at, n], sure=False)


def _groups(like: dict[int, list[int]]) -> Iterator[list[int]]:
    seen: set[int] = set()
    for first in sorted(like):
        group, todo = [], [first]
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                group.append(n)
                todo += like[n]
        if group:
            yield sorted(group)


def _best(books: list[_Book], group: list[int]) -> int:
    """The one that stays the book: what the user typed, its place in a cycle, then the best file as elsewhere."""
    from .book_cycles import has_cycle
    from .book_duplicates import ranked

    order = {c.id: n for n, c in enumerate(ranked([books[n].main for n in group]))}
    typed = {"title", "series_name", "number", "creators"}

    def place(n: int) -> tuple:
        main = books[n].main
        cycle = has_cycle(main)
        return not typed & locked_fields(main), not (cycle and main.number), not cycle, order[main.id]

    return min(group, key=place)


# --- writing a link ---------------------------------------------------------------------------------------------------

_LINK = ("book_id", "file_role", "series_id", "series_name", "attachment_label", "version_default", "suggested_book_id",
         "book_ref", "meta_status", "locked_fields_json")
_TYPE = ("book_type", "locked_fields_json")


def _values(row, names) -> dict:
    return {name: getattr(row, name) for name in names}


def _write(row, values: dict) -> None:
    for name, value in values.items():
        setattr(row, name, value)


def _part_of(db: Session, fix: corrections.Fix) -> dict:
    """The book the file is part of, said as the correction says it while it is that one."""
    comic = db.get(Comic, fix.entity_id)
    if comic is None or comic.book_id is None:
        return {"part_of": None}
    for value in (fix.old["part_of"], fix.new["part_of"]):
        if _id_in(value) == comic.book_id:
            return {"part_of": value}
    book = db.get(Comic, comic.book_id)
    return {"part_of": _said(book.title if book is not None else None, comic.book_id)}


def _takes(db: Session, book_id: int, files: list[Comic]) -> Comic:
    """The book ``files`` go to; ValueError: it cannot take them."""
    book = db.get(Comic, book_id)
    if book is None or book.trashed or book.missing or book.book_id is not None:
        raise ValueError(BOOK_GONE)
    if problem := _room_for(files_of(db, book), files):
        raise ValueError(problem)
    return book


def _relink(db: Session, fix: corrections.Fix) -> dict:
    comic = db.get(Comic, fix.entity_id)
    series = db.get(Series, comic.series_id) if comic.series_id else None
    kept = {"file": _values(comic, _LINK),
            "series": _values(series, [c.key for c in Series.__mapper__.column_attrs]) if series is not None else None,
            "children": list(db.scalars(select(Comic.id).where(Comic.book_id == comic.id))), "comic_ids": [comic.id]}
    if fix.new["part_of"] is None:
        book_files.unlink(db, comic, sidecar=False)
        return kept
    book = _takes(db, _id_in(fix.new["part_of"]), files_of(db, comic))
    before = _values(book, _TYPE)
    book_files.link(db, comic, book, ROLE_FORMAT, sidecar=False)
    return kept | {"type": [before, _values(book, _TYPE)], "comic_ids": [comic.id, book.id, *kept["children"]]}


def _relink_back(db: Session, fix: corrections.Fix) -> None:
    comic, kept = db.get(Comic, fix.entity_id), fix.kept
    book_files.give_up(db, comic)  # its marks come back with it
    joined = db.get(Comic, comic.book_id) if comic.book_id is not None else None
    if joined is None:  # what was linked to it since goes along, as with every link
        home = _takes(db, kept["file"]["book_id"], files_of(db, comic)).id
        since = select(Comic).where(Comic.book_id == comic.id)
    else:
        home = comic.id
        since = select(Comic).where(Comic.book_id == joined.id, Comic.id.in_(kept["children"]))
        before, after = kept["type"]
        if _values(joined, _TYPE) == after:
            _write(joined, before)
        if kept["file"]["book_id"] is not None:
            _takes(db, kept["file"]["book_id"], [comic])
    for child in db.scalars(since):
        child.book_id = home
    _write(comic, kept["file"] | {"series_id": _series_back(db, kept["series"])})
    if comic.book_id is not None and comic.file_role == ROLE_FORMAT:
        book_files.bring(db, comic, db.get(Comic, comic.book_id))
    db.flush()
    cleanup_empty_series(db)


def _series_back(db: Session, kept: dict | None) -> int | None:
    """The series the file left: the one of its key, or made again when the link emptied it."""
    if kept is None:
        return None
    row = db.scalar(select(Series).where(Series.library_id == kept["library_id"], Series.key == kept["key"]))
    if row is None:
        row = Series(**kept)
        if db.get(Series, kept["id"]) is not None:  # the freed id went to another series
            row.id = None
        db.add(row)
        db.flush()
    return row.id


# --- one cycle in two series ------------------------------------------------------------------------------------------

def _cycles(db: Session) -> Iterator[corrections.Fix]:
    from .book_cycles import is_cycle

    held: dict[Series, list[_Book]] = defaultdict(list)
    for book in _books(db):
        if book.main.series is not None:
            held[book.main.series].append(book)
    apart = {frozenset(pair) for pair in db.execute(select(SeriesMerge.source_id, SeriesMerge.target_id).where(
        SeriesMerge.undone_at.is_not(None)))}
    order = sorted(held, key=lambda s: (series_rules.name_by(s) != series_rules.OWNER, -len(held[s]), s.id))
    near = defaultdict(list)
    for n, series in enumerate(order):
        for key in {(series.library_id, _cycle(series)), *((series.library_id, None, a) for b in held[series]
                                                           for a in b.authors)}:
            near[key].append(n)
    taken: set[int] = set()
    for a, b in sorted({pair for ids in near.values() if len(ids) <= MANY for pair in itertools.combinations(ids, 2)}):
        target, source = order[a], order[b]
        if a in taken or b in taken or not series_rules.joinable(source) or not series_rules.year_free(target) \
                or frozenset((source.id, target.id)) in apart or not _one_name(target, source) \
                or not any(is_cycle(s, [b.main for b in held[s]]) for s in (target, source)) \
                or not _one_cycle(held[target], held[source]):
            continue
        taken |= {a, b}  # a third one comes with the next list
        titles = [_name(b.main) for b in held[source]]
        shown = ", ".join(titles[:SHOWN]) + (", ..." if len(titles) > SHOWN else "")
        yield corrections.Fix("series", target.id, target.name, {"joined": None},
                              {"joined": _said(f"{source.name}: {shown}", source.id)}, ONE_CYCLE, sure=False)


def _one_name(a: Series, b: Series) -> bool:
    from .dump_book_frames import name_info, same_name

    return _cycle(a) == _cycle(b) or same_name(name_info(f"{a.name}.epub"), name_info(f"{b.name}.epub"))


def _one_cycle(mine: list[_Book], theirs: list[_Book]) -> bool:
    """An author in common, and no volume is another book in each. Copies of a single book are no cycle, but one book
    kept as two."""
    pairs = list(itertools.product(mine, theirs))
    if all(_one_book(a, b) for a, b in pairs):
        return False
    return any(authors_meet(a.authors, b.authors) for a, b in pairs) and not any(
        a.main.number_value is not None and a.main.number_value == b.main.number_value
        and not dump_books.languages_differ(a.main, b.main) and not _one_book(a, b) for a, b in pairs)


def _joined(db: Session, fix: corrections.Fix) -> dict:
    source = _id_in(fix.new["joined"])
    if db.scalar(select(SeriesMerge.id).where(SeriesMerge.target_id == fix.entity_id, SeriesMerge.source_id == source,
                                              SeriesMerge.undone_at.is_(None)).limit(1)) is not None:
        return dict(fix.new)
    return {"joined": None if db.get(Series, source) is not None else ""}  # "": the other series is gone


def _merge(db: Session, fix: corrections.Fix) -> dict:
    from . import series_merge

    out = series_merge.merge(db, db.get(Series, _id_in(fix.new["joined"])), db.get(Series, fix.entity_id))
    return {"merge_id": out["merge_id"], "comic_ids": out["comic_ids"]}


def _part(db: Session, fix: corrections.Fix) -> None:
    from . import series_merge

    series_merge.undo(db, fix.kept["merge_id"])


# --- the universe in a series' name -----------------------------------------------------------------------------------

def _universes(db: Session) -> Iterator[corrections.Fix]:
    from .book_universes import namer

    named = namer(db)
    for series in db.scalars(select(Series).join(Library, Library.id == Series.library_id).where(
            Library.kind == KIND_BOOK, Library.is_dump.is_(False), Series.universe.is_(None)).order_by(Series.id)):
        if name := named(series.name):
            yield corrections.Fix("series", series.id, series.name, {"universe": None}, {"universe": name}, IN_NAME,
                                  sure=False)


def _give_universe(db: Session, fix: corrections.Fix) -> dict:
    """The universe, and its tag on the series' books, as the series editor gives them."""
    from .library import tag_series_universe
    from .tag_links import sources_of

    series = db.get(Series, fix.entity_id)
    kept = {"universe_ai": series.universe_ai}
    series.universe, series.universe_ai = fix.new["universe"], None
    db.flush()
    before = {i: set(sources_of(db, i)) for i in db.scalars(select(Comic.id).where(Comic.series_id == series.id))}
    changed = [c.id for c in tag_series_universe(db, series)]
    return kept | {"comic_ids": changed, "tags": [[i, sorted(set(sources_of(db, i)) - before[i])] for i in changed]}


def _take_universe(db: Session, fix: corrections.Fix) -> None:
    """The tag goes with it while it is still the app's (a tag the user chose since stays)."""
    from .tag_links import AUTO, sources_of

    series = db.get(Series, fix.entity_id)
    series.universe, series.universe_ai = fix.old["universe"], fix.kept["universe_ai"]
    for comic_id, tag_ids in fix.kept["tags"]:
        comic = db.get(Comic, comic_id)
        if comic is not None:
            sources = sources_of(db, comic_id)
            comic.tags = [t for t in comic.tags if t.id not in tag_ids or sources.get(t.id) != AUTO]


corrections.register(corrections.Kind(
    "book_apart", "Files that look like another book",
    "Formats and quality versions whose volume, or title and file name, are not those of the book they are part of. "
    "Each becomes a book of its own, or part of the book it does look like. The files stay where they are; “Tidy up "
    "folders” later moves such a file to its own place.", _apart, _relink, _relink_back, 40, _part_of))
corrections.register(corrections.Kind(
    "book_together", "One book kept as two",
    "Books in one language that share an ISBN, the title and author, the file name, or the volume of a cycle. One "
    "becomes another format or a quality version of the other; both files stay, each with its own reading position. The "
    "files stay where they are; “Tidy up folders” later puts them together under the book's name.",
    _together, _relink, _relink_back, 41, _part_of))
corrections.register(corrections.Kind(
    "cycle_together", "One cycle in two series",
    "Two series with the same name and an author in common. The smaller one is merged into the other, as on the series "
    "page. The files stay where they are; “Tidy up folders” later puts the books into one folder.",
    _cycles, _merge, _part, 42, _joined))
corrections.register(corrections.Kind(
    "series_universe", "Universes that a series' name says",
    "Book series without a universe whose name says one: a universe of your library or a well-known one. Their books "
    "get its tag, as when you type it yourself.", _universes, _give_universe, _take_universe, 43))
