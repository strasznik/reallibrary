"""0.70: books are filed by author, not by publisher. A Books library has its own folder templates (Admin ->
Libraries -> Naming): ``folder_template_book`` (default "{author}/{series}") for a book in a cycle and
``folder_template_book_single`` (default "{author}/{title}") for a book without one (its series is only the stand-in
named after its title, ``book_cycles.stand_in``). Comics, manga and artbooks keep ``folder_template``.

``{author}`` = the book's first author: the author entity's display name (``book_authors``: one folder for every
spelling of one person), else the first "author" / "writer" of its creators, else "Unknown Author". Fields: {author},
{series}, {title}, {year}, {publisher}. Every part is made path-safe (``organizer._safe_component``). Used by the
Dump accept (``organizer.build_destination``) and Tidy up folders (``reorganize``), which moves a book with its other
formats and attachments (they follow the book's row)."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import settings_store
from ..models import Author, AuthorAlias, BookAuthor, Comic

UNKNOWN_AUTHOR = "Unknown Author"
DEFAULT = "{author}/{series}"
DEFAULT_SINGLE = "{author}/{title}"


def templates(db: Session) -> tuple[str, str]:
    return ((settings_store.get_setting(db, "folder_template_book") or DEFAULT).strip() or DEFAULT,
            (settings_store.get_setting(db, "folder_template_book_single") or DEFAULT_SINGLE).strip() or DEFAULT_SINGLE)


def _entity_name(db: Session, spelling: str) -> str:
    """The display name of the author entity a spelling belongs to (read only), else the spelling."""
    from .authors import author_key

    key = author_key(spelling)
    if key:
        name = db.scalar(select(Author.name).join(AuthorAlias, AuthorAlias.author_id == Author.id)
                         .where(AuthorAlias.key == key))
        if name:
            return name
    return spelling


def linked_authors(db: Session) -> dict[int, str]:
    """{comic id: the name of its first linked author entity} of every book, for a pass over a whole library."""
    out: dict[int, str] = {}
    for comic_id, name in db.execute(select(BookAuthor.comic_id, Author.name)
                                     .join(Author, BookAuthor.author_id == Author.id)
                                     .order_by(BookAuthor.comic_id, BookAuthor.position, Author.id)):
        out.setdefault(comic_id, name)
    return out


def first_author(db: Session, comic: Comic | None, typed: str | None = None,
                 linked: dict[int, str] | None = None) -> str:
    """The first author of a book: ``typed`` (a Dump card's "Author", ";" between people) first, then the book's
    linked author entity (``linked``: ``linked_authors`` read before), then its creators."""
    from .book_authors import split_names

    if typed and (names := split_names(typed)):
        return _entity_name(db, names[0])
    if comic is not None and comic.id:
        name = linked.get(comic.id) if linked is not None else db.scalar(
            select(Author.name).join(BookAuthor, BookAuthor.author_id == Author.id)
            .where(BookAuthor.comic_id == comic.id).order_by(BookAuthor.position, Author.id).limit(1))
        if name:
            return (split_names(name) or [name])[0]  # an entity named "A; B; C" (read that way): the first person
    if comic is not None:
        creators = json.loads(comic.creators_json or "{}")
        for role in ("author", "writer"):
            for name in creators.get(role) or []:
                if isinstance(name, str) and name.strip():
                    return _entity_name(db, (split_names(name) or [name.strip()])[0])
    return UNKNOWN_AUTHOR


def folder_parts(db: Session, *, author: str, series: str | None, title: str | None, year: int | None = None,
                 publisher: str | None = None) -> list[str]:
    """The folders below the library for a book (``series`` empty or only the title: the single template)."""
    from .book_cycles import stand_in
    from .organizer import _safe_component, render_template, safe_folder

    cycle, single = templates(db)
    in_cycle = bool((series or "").strip()) and not stand_in(series, title)
    template = cycle if in_cycle else single
    if not in_cycle and "{series}" in template and "{title}" not in template:
        template = template.replace("{series}", "{title}")
    values = {
        "author": _safe_component(author or UNKNOWN_AUTHOR),
        "series": _safe_component(series) if in_cycle else "",
        "title": _safe_component(title or series or "Untitled"),
        "year": str(year) if year else "",
        "publisher": _safe_component(publisher) if publisher else "",
    }
    folder = render_template(template, values)
    return [safe_folder(p) for p in folder.split("/") if p.strip()] or [safe_folder(values["author"])]


def for_comic(db: Session, comic: Comic, linked: dict[int, str] | None = None) -> list[str]:
    """Where a library book's own row belongs (its series name, title, first author; ``linked``: ``first_author``)."""
    series = comic.series.name if comic.series is not None else comic.series_name
    return folder_parts(db, author=first_author(db, comic, linked=linked), series=series,
                        title=comic.title or comic.series_name, year=comic.year, publisher=comic.publisher_name)


def same_title_folder(db: Session, library_id: int, series: str | None, title: str | None, author: str):
    """The folder of a library book of this title (its own row, by title or stand-in series) whose first author is
    this one, or unknown on either side: another format of one book stays in one folder (a PDF without metadata
    next to its EPUB, or the other way round) instead of one under the author and one under "Unknown Author". None
    when there is no such book, or books of that title lie in more than one folder."""
    from pathlib import Path

    from .authors import author_key
    from .filename_parser import series_key

    key = series_key(title or series or "")
    if not key:
        return None
    rows = db.scalars(select(Comic).where(Comic.library_id == library_id, Comic.book_id.is_(None),
                                          Comic.missing.is_(False), Comic.trashed.is_(False),
                                          Comic.file_role.in_(("", "book")) | Comic.file_role.is_(None)))
    folders = set()
    for c in rows:
        if series_key(c.title or c.series_name or "") != key:
            continue
        other = first_author(db, c)
        if UNKNOWN_AUTHOR in (author, other) or author_key(other) == author_key(author):
            folders.add(str(Path(c.path).parent))
    return Path(folders.pop()) if len(folders) == 1 else None
