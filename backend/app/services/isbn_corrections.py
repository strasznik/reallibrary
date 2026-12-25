"""Corrections of stored ISBNs and of what the online catalogues filled in (services/corrections.py), judged from what the
database keeps: the page texts of collected editions (``contents_text``), the catalogues' answers (``isbn_cache``) and the
note of the last lookup (``Comic.isbn_meta_json``).

``isbn``, one correction per item, with every field it concerns:

* an ISBN read from the pages that is another book's: an advert's, a boxed set's, a damaged number (``isbn_pages.own``).
  The one on the imprint page takes its place, or none;
* an ISBN whose catalogue record is of another book (``isbn_match``). One from the file's own data or its name is doubtful:
  the catalogue may be the one that is wrong. It is not ticked, and applying it locks the empty field, because the next
  reading of the file would find it again;
* the values such a record filled in (``isbn_lookup.filled_by_record``: nothing the user locked or changed since), and
  printed page counts that cannot be the item's (``isbn_lookup.page_count``).

An ISBN the user typed is never proposed, nor are its record's values.

``isbn_series``: a book filed under a publisher's line ("Modern Classics") that a catalogue gave as its series before a
series needed a volume (``isbn_lookup.cycle_of``); it goes back to a series of its own title."""

from __future__ import annotations

import json
from collections.abc import Iterator

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from ..models import KIND_BOOK, Comic, ContentsText, IsbnCache, Library
from . import corrections, isbn_lookup, proposals
from .book_types import GENRE
from .contents_text import kept
from .isbn import alternates, find_all
from .isbn_match import against
from .isbn_pages import Own, own
from .library import get_or_create_tag, lock, locked_fields

BY_ADVERT = "This ISBN stands in an advert for another book in the file"
BY_IMPRINT = "The imprint page has another ISBN"
BY_DAMAGED = "This ISBN was read from a damaged number"
BY_ALTERNATE = "One of the other ISBNs is an advertised book's or was read from a damaged number"
BY_RECORD = "The catalogue has another book under this ISBN"
BY_VALUES = "Filled in from the catalogue record of another book"
BY_PAGES = "The item cannot have this many printed pages"
FROM_PAGES = ("indicia", "ai")  # an ISBN read from the page texts, or picked there by the AI
FROM_FILE = ("filename", "epub", "pdf", "mobi", "fb2", "comicinfo")
VALUES = isbn_lookup.CLEARED  # plain columns a record fills; ``genres`` besides


def _genres(comic: Comic) -> list[str]:
    return sorted(t.name for t in comic.tags if t.kind == GENRE)


def _stored(comic: Comic, field: str):
    return {"isbn_alternates": alternates, "genres": _genres}.get(field, lambda c: getattr(c, field))(comic)


def _label(comic: Comic) -> str:
    number = f" #{comic.number}" if comic.number else ""
    title = f" - {comic.title}" if comic.title and comic.title != comic.series_name else ""
    return f"{comic.series_name or ''}{number}{title}".strip(" -") or comic.file_name


class _Records:
    """The catalogues' answers, read once: ``of(isbn)`` = its records, whatever their age."""

    def __init__(self, db: Session):
        self.rows = list(db.scalars(select(IsbnCache)))  # held: ``isbn_lookup`` finds them in the session
        self.known: dict[str, list[dict]] = {}
        for row in self.rows:
            source, _, isbn = row.key.partition(":")
            if source in isbn_lookup.SOURCES and '"none"' not in row.payload[:12]:
                try:
                    record = json.loads(row.payload)
                except ValueError:
                    continue
                if isinstance(record, dict) and not record.get("none"):
                    self.known.setdefault(isbn, []).append(record)

    def of_another(self, comic: Comic, isbn: str) -> bool:
        records = self.known.get(isbn)
        return bool(records) and all(against(comic, r) for r in records)


def _damaged(isbn: str, read: list[str]) -> bool:
    """The first ten digits of an ISBN-13 with a misread or missing digit, taken for an ISBN-10 before."""
    return isbn[3:6] in ("978", "979") and isbn not in read


def _why_wrong(comic: Comic, printed: Own, read: list[str], records: _Records) -> str | None:
    """Why the item's ISBN is another book's, or None. ``read``: every ISBN in its page texts."""
    isbn = comic.isbn
    if comic.isbn_source in FROM_PAGES:
        if isbn in printed.others:
            return BY_ADVERT
        if isbn in read and printed.isbns and isbn not in printed.isbns:
            return BY_IMPRINT
        if comic.isbn_source == "indicia" and _damaged(isbn, read):
            return BY_DAMAGED
    if records.of_another(comic, isbn) and not (printed.sure and isbn in printed.isbns):
        return BY_RECORD
    return None


def _propose(db: Session) -> Iterator[corrections.Fix]:
    records = _Records(db)
    rows = select(Comic).where(
        Comic.missing.is_(False), Comic.trashed.is_(False), Comic.file_role != "attachment", Comic.issn.is_(None),
        or_(Comic.isbn.is_not(None), Comic.print_pages.is_not(None))
    ).options(selectinload(Comic.tags), joinedload(Comic.library))
    for comic in corrections.in_portions(db, rows, Comic.id):
        typed = comic.isbn_source == "manual" or "isbn" in locked_fields(comic)
        old: dict = {}
        new: dict = {}
        reason, sure = None, True
        texts = kept(db.get(ContentsText, comic.id)) if comic.isbn and not typed and comic.isbn_source in FROM_PAGES else []
        printed, read = own(texts, comic.number_value), find_all("\n".join(texts))
        if comic.isbn and not typed:
            reason = _why_wrong(comic, printed, read, records)
            if reason:
                sure = comic.isbn_source in FROM_PAGES
                right = next((i for i in printed.isbns if i != comic.isbn and not records.of_another(comic, i)), None)
                old["isbn"], new["isbn"] = comic.isbn, right
            known = alternates(comic)
            better = [i for i in dict.fromkeys([*(printed.ranked() if reason else ()), *known])
                      if i not in printed.others and i not in (old.get("isbn"), new.get("isbn"))
                      and not (texts and _damaged(i, read))]
            if better != known:
                reason = reason or BY_ALTERNATE
                old["isbn_alternates"], new["isbn_alternates"] = known, better
        meta = isbn_lookup.meta_of(comic)
        filler = meta.get("record_isbn") or meta.get("isbn")
        if filler and comic.isbn_source != "manual" and (
                filler == old.get("isbn") or filler in printed.others or records.of_another(comic, filler)):
            values = isbn_lookup.filled_by_record(db, comic)
            old |= values
            new |= {field: [] if field == "genres" else None for field in values}
            reason = reason or (BY_VALUES if values else None)
        if comic.print_pages and "print_pages" not in old and isbn_lookup.page_count(comic, comic.print_pages) is None:
            old["print_pages"], new["print_pages"] = comic.print_pages, None
            reason = reason or BY_PAGES
        if reason:
            yield corrections.Fix("comic", comic.id, _label(comic), old, new, reason, sure)


def _current(db: Session, fix: corrections.Fix) -> dict:
    comic = db.get(Comic, fix.entity_id)
    return {field: _stored(comic, field) for field in fix.old}


def _apply(db: Session, fix: corrections.Fix) -> dict:
    """Writes the correction; the item is looked up again. Returns what the undo needs: the states next to the corrected
    fields, and which other formats of the book lost the same values."""
    comic = db.get(Comic, fix.entity_id)
    before = {name: getattr(comic, name) for name in ("isbn_source", "isbn_lookup", "isbn_meta_json", "language",
                                                      "language_source")}
    formats = isbn_lookup.clear_filled(db, comic, {f: v for f, v in fix.old.items() if f in (*VALUES, "genres")})
    if "isbn_alternates" in fix.new:
        comic.isbn_alternates = json.dumps(fix.new["isbn_alternates"]) if fix.new["isbn_alternates"] else None
    held = False
    if "isbn" in fix.new:
        held = not fix.new["isbn"] and comic.isbn_source in FROM_FILE
        comic.isbn, comic.isbn_source = fix.new["isbn"], "indicia" if fix.new["isbn"] else None
        if held:
            lock(comic, "isbn")
    comic.isbn_lookup = None
    meta = isbn_lookup.meta_of(comic)
    if "isbn" in fix.new:
        comic.isbn_meta_json = None
    elif meta.get("fields"):
        gone = {"tags" if field == "genres" else field for field in fix.new}
        meta["fields"] = {field: source for field, source in meta["fields"].items() if field not in gone}
        comic.isbn_meta_json = json.dumps(meta, ensure_ascii=False)
    withdrawn = proposals.withdraw(db, "description", comic.id, "isbn:") if fix.reason != BY_PAGES else 0
    return {**before, "locked": held, "formats": {str(cid): fields for cid, fields in formats.items()},
            "comic_ids": sorted(formats), "withdrawn": withdrawn, "note": comic.isbn_meta_json}


def _forget_lookup(db: Session, comic: Comic, fix: corrections.Fix) -> set[str]:
    """Empties what a lookup has filled in since the correction (returned): with the old note back, nothing would say that
    a catalogue gave it."""
    kept = fix.kept or {}
    if "note" not in kept or comic.isbn_meta_json == kept["note"]:
        return set()
    earlier = json.loads(kept["note"] or "{}").get("fields") or {}
    filled = {field: value for field, value in isbn_lookup.filled_by_record(db, comic).items()
              if ("tags" if field == "genres" else field) not in earlier}
    formats = isbn_lookup.clear_filled(db, comic, filled)
    kept["comic_ids"] = sorted({*(kept.get("comic_ids") or ()), *formats})
    if "isbn" in fix.new:
        proposals.withdraw(db, "description", comic.id, "isbn:")
    return set(filled)


def _undo(db: Session, fix: corrections.Fix) -> None:
    comic, back = db.get(Comic, fix.entity_id), dict(fix.kept or {})
    emptied = _forget_lookup(db, comic, fix)
    for field, value in fix.old.items():
        if field == "genres":
            comic.tags = [t for t in comic.tags if t.kind != GENRE] + [
                get_or_create_tag(db, GENRE, name, raw=True) for name in value]
        elif field == "isbn_alternates":
            comic.isbn_alternates = json.dumps(value) if value else None
        else:
            setattr(comic, field, value)
    for name in ("isbn_source", "isbn_lookup", "isbn_meta_json"):
        setattr(comic, name, back.get(name))
    if "language" in {*fix.old, *emptied}:  # else it is the item's own, maybe the user's since
        comic.language, comic.language_source = back.get("language", fix.old.get("language")), back.get("language_source")
    if back.get("withdrawn"):
        comic.isbn_lookup = None  # the lookup proposes the description again, from its cache
    if back.get("locked"):
        comic.locked_fields_json = json.dumps(sorted(locked_fields(comic) - {"isbn"}))
    for cid, fields in (back.get("formats") or {}).items():
        other = db.get(Comic, int(cid))
        for field in fields if other is not None else ():
            if getattr(other, field) in (None, "") and field not in locked_fields(other):
                setattr(other, field, fix.old[field])
                if field == "language":
                    other.language_source = "isbn"


def _lines(db: Session) -> Iterator[corrections.Fix]:
    records = _Records(db)
    rows = select(Comic).join(Library, Library.id == Comic.library_id).where(
        Library.kind == KIND_BOOK, Library.is_dump.is_(False), Comic.book_id.is_(None), Comic.missing.is_(False),
        Comic.trashed.is_(False), Comic.number.is_(None), Comic.isbn_meta_json.like('%"series"%')).order_by(Comic.id)
    from .filename_parser import series_key

    for comic in db.scalars(rows):
        meta = isbn_lookup.meta_of(comic)
        title = (comic.title or "").strip()
        if "series" not in (meta.get("fields") or {}) or not title or "series_name" in locked_fields(comic):
            continue
        name = series_key(comic.series_name or "")
        lines = {series_key(record["series"]) for isbn in (meta.get("record_isbn"), meta.get("isbn"))
                 for record in records.known.get(isbn or "", ()) if record.get("series") and not record.get("volume")}
        if name in lines and name != series_key(title) \
                and isbn_lookup.cycle_of(db, comic.series_name, None, comic.id) is None:
            yield corrections.Fix("comic", comic.id, _label(comic), {"series_name": comic.series_name},
                                  {"series_name": title}, "A catalogue named this series without a volume")


corrections.register(corrections.Kind(
    key="isbn", label="Wrong ISBNs and what they filled in",
    hint="ISBNs that belong to another book (an advert in the file, a damaged number, another book in the catalogue), "
         "and the page count, year, publisher or description its record filled in. An ISBN you typed is never listed. "
         "The item is looked up again when the online catalogues are on.",
    propose=_propose, apply=_apply, undo=_undo, current=_current, order=40))
corrections.register(corrections.Kind(
    key="isbn_series", label="Publishers' lines taken for a series",
    hint="Books whose series is only the line of a publisher, as an online catalogue named it without a volume. The book "
         "gets a series of its own title again.",
    propose=_lines, order=45))
