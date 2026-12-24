"""Books read before the Anna's Archive file names were read in full
(``books.parse_book_filename``: every author, the publisher, the year of the edition part, an ISBN also in a name
cut by the length limit) get what their name says, once after the update. Database only: the file name is stored.

What the name says is the lowest source, so a field is written only when nobody filled it: never a field the user
locked or edited in the Dump (``edited_json``), never over a value that is there. The one exception is a Dump book
whose title (or stand-in series) is still the whole file name ("Title -- Author -- ... -- Anna's Archive"): that
was never a real title (a title or series the user typed in the proposal is the proposal's and stays). Dump books that changed are proposed again by the caller (``changed_dump``).
"""

import json
import logging

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import Comic, Library, OrganizeItem
from . import isbn as isbn_svc
from .book_authors import book_names, set_book_authors
from .books import _annas_archive, file_stem, fix_mojibake, parse_book_filename
from .library import fill_series_publisher, locked_fields
from .publishers import canonical

log = logging.getLogger(__name__)

SEP = " -- "


def candidates_query():
    """Own rows of books (Dump and Books libraries) whose file name has Anna's Archive's " -- " parts."""
    return (select(Comic).join(Library, Library.id == Comic.library_id)
            .where(or_(Library.kind == "book", Library.is_dump.is_(True)), Comic.format == "book",
                   Comic.book_id.is_(None), Comic.missing.is_(False), Comic.trashed.is_(False),
                   Comic.file_name.like(f"%{SEP}%")))


def refill(db: Session, comic: Comic, edited: set[str], in_dump: bool) -> list[str]:
    """Fills what the name says into ``comic``'s empty, unlocked, unedited fields; returns the fields written."""
    stem = file_stem(comic.file_name)
    if _annas_archive(fix_mojibake(stem)) is None:
        return []
    named = parse_book_filename(stem)
    locked = locked_fields(comic)
    done: list[str] = []
    if in_dump and named["title"]:  # the whole file name stored as the title by older versions (the proposal's
        for field in ("title", "series_name"):  # title/series the user typed is the proposal's: it stays)
            value = getattr(comic, field) or ""
            if SEP in value and field not in locked:
                setattr(comic, field, named["title"])
                done.append(field)
    if named["year"] and not comic.year and "year" not in locked and "year" not in edited:
        comic.year = named["year"]
        done.append("year")
    if named["publisher"] and not comic.publisher_name and "publisher_name" not in locked \
            and "publisher" not in edited:
        comic.publisher_name = canonical(db, named["publisher"][:255], book=True)
        fill_series_publisher(db, comic)
        done.append("publisher_name")
    if named["authors"] and "author" not in edited and not book_names(comic) \
            and set_book_authors(db, comic, named["authors"], "filename"):
        done.append("authors")
    if named["isbn"] and not comic.isbn and isbn_svc.apply(comic, [(named["isbn"], "filename")]):
        done.append("isbn")
    return done


def refill_all(db: Session) -> dict:
    """The one-time pass: {"changed": [comic ids], "changed_dump": [ids of Dump books to propose again]}."""
    changed: list[int] = []
    dump: list[int] = []
    for comic, is_dump in db.execute(candidates_query().add_columns(Library.is_dump)).all():
        item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id)) if is_dump else None
        try:
            edited = set(json.loads(item.edited_json or "[]")) if item is not None else set()
        except ValueError:
            edited = set()
        fields = refill(db, comic, edited, bool(is_dump))
        if fields:
            changed.append(comic.id)
            if is_dump:
                dump.append(comic.id)
            log.info("Book name read again: comic %s filled %s", comic.id, ", ".join(fields))
    db.flush()
    return {"changed": changed, "changed_dump": dump}
