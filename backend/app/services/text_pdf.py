"""A lone PDF in the Dump that reads like a book is proposed as a book.

The Dump's hint folders and file types decide most files (``scanner.content_kind``). A PDF outside the hint folders
was always proposed as a comic, but a PDF is as often a novel or a non-fiction book exported to PDF. The pages tell
them apart: a scanned comic has no text layer (one full-page picture per page), a book has hundreds of characters on
every page and few or no pictures. Magazines have text too, but usually many pictures per page.

When the scanner opens such a PDF anyway (cover, language, ISBN), it samples a few pages spread over the file
(``SAMPLE_AT``: front matter is thin, so never only the first pages) and stores the medians on the row
(``Comic.pdf_page_chars``, ``Comic.pdf_page_images``; None = not sampled: not a Dump PDF outside the hint folders, or
read by an older version). ``reads_as_book`` decides from them; the scanner then reads the file as a book (author and
title from its name, the format "book") and the Dump proposes the Books library, with the reason on the card
(``card``). The existing rules come first: the hint folders, an artbook name, a magazine name (``magazines.propose``
still sends an issue-like name to Magazines), and the user's library or format choice on the card always wins.
Files in libraries are never sampled nor reclassified; nothing is rendered, only a few pages' objects are walked.
"""
from __future__ import annotations

import json
from pathlib import Path
from statistics import median

from sqlalchemy.orm import Session

from ..models import KIND_BOOK, Comic, Library, OrganizeItem

TEXT_PAGE_CHARS = 800  # median characters of the sampled pages at or above this: a real text layer
# a lower median is enough when the file name reads "Author - Title" (a sparse layout, short chapters)
NAMED_PAGE_CHARS = 400
# median image objects per sampled page at or above this: a magazine-like layout (pictures on every page)
IMAGE_HEAVY_PAGE = 3
SAMPLE_AT = (0.2, 0.5, 0.8)  # where the sampled pages lie in the file
REASON = "text_pdf"  # the Dump card's reason code (frontend: components/DumpExtras.tsx)


def sample_pages(count: int) -> list[int]:
    """The page indexes sampled from a PDF of ``count`` pages (spread over the file, each once)."""
    if count <= 0:
        return []
    return sorted({min(count - 1, int(count * at)) for at in SAMPLE_AT})


def measure(container) -> tuple[int | None, int | None]:
    """(median characters, median image objects) of the sampled pages of an open ``archive.PdfContainer``;
    (None, None) when no sampled page could be read."""
    found = [layout for index in sample_pages(container.page_count())
             if (layout := container.page_layout(index)) is not None]
    if not found:
        return None, None
    return int(median(c for c, _ in found)), int(median(i for _, i in found))


def wants_sample(library: Library | None, path: Path) -> bool:
    """A PDF in the Dump that no hint folder, file type or artbook word has decided (``content_kind`` says
    "comic" only because nothing else said anything)."""
    from .books import file_ext
    from .scanner import DUMP_KIND_FOLDERS, content_kind

    if library is None or not library.is_dump or file_ext(path.name) != ".pdf":
        return False
    try:
        parts = path.relative_to(library.path).parts
    except ValueError:
        return False
    if len(parts) > 1 and parts[0].lower() in DUMP_KIND_FOLDERS:
        return False  # Dump/Comics says "comic" as plainly as Dump/Books says "book"
    return content_kind(library, path) == "comic"


def _magazine_name(name: str) -> bool:
    from .books import file_stem
    from .magazines import parse

    return parse(file_stem(name), generic=True) is not None


def _author_title_name(name: str) -> bool:
    """"Author - Title.pdf": a name the book parser reads an author from, written with a dash between the parts."""
    from .books import file_stem, parse_book_filename

    stem = file_stem(name)
    return " - " in stem and bool(parse_book_filename(stem)["authors"])


def reads_as_book(chars: int | None, images: int | None, name: str) -> bool:
    """Whether a sampled Dump PDF (``measure``) reads like a book: a real text layer, not a magazine-like layout
    of many pictures per page, not a name that looks like a magazine issue."""
    if chars is None or images is None or images >= IMAGE_HEAVY_PAGE:
        return False
    if chars < NAMED_PAGE_CHARS:
        return False  # no text layer (a scanned comic): a comic, as before
    if _magazine_name(name):
        return False
    return chars >= TEXT_PAGE_CHARS or _author_title_name(name)


def scanned_as_book(library: Library | None, path: Path, comic: Comic) -> bool:
    """The scanner: this Dump PDF, sampled just now, is read as a book."""
    return wants_sample(library, path) and reads_as_book(comic.pdf_page_chars, comic.pdf_page_images, path.name)


def card(db: Session, item: OrganizeItem | None, comic: Comic) -> str | None:
    """The Dump card's reason (``REASON``) when the proposal goes to a Books library because the PDF reads like a
    book; None when the user chose the library, or the proposal goes elsewhere. Database only."""
    if item is None or not item.library_id or comic.pdf_page_chars is None:
        return None
    if "library_id" in set(json.loads(item.edited_json or "[]")):
        return None
    library = db.get(Library, item.library_id)
    if library is None or library.kind != KIND_BOOK:
        return None
    return REASON if scanned_as_book(comic.library, Path(comic.path), comic) else None
