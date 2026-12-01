"""A lone PDF in the Dump that reads like a book is proposed as a book; a book catalogue's word on its ISBN decides
over the pages.

The Dump's hint folders and file types decide most files (``scanner.content_kind``). A PDF outside the hint folders
was always proposed as a comic, but a PDF is as often a novel or a non-fiction book exported to PDF. Two signals tell
them apart, strongest first:

1. **The ISBN's catalogue record** (``catalog_kind``). Comics carry ISBNs too (TPBs, albums, manga volumes), so an
   ISBN alone proves nothing; what the catalogue files it under does. A record whose subjects or categories name
   comics, graphic novels or manga (``COMIC_SUBJECTS``, ``MANGA_SUBJECTS``) says comic (or manga); a record with
   subjects and none of them says book. Only answers already in ``isbn_cache`` are read: the records the ISBN lookup
   fetched (``services/isbn_lookup.py``, only while the user has it switched on). Nothing here asks a catalogue.
2. **The text layer** (``reads_as_book``). A scanned comic has no text layer (one full-page picture per page), a book
   has hundreds of characters on every page and few or no pictures; magazines have text too, but usually many
   pictures per page. When the scanner opens such a PDF anyway (cover, language, ISBN), it samples a few pages spread
   over the file (``SAMPLE_AT``: front matter is thin, so never only the first pages) and stores the medians on the
   row (``Comic.pdf_page_chars``, ``Comic.pdf_page_images``; None = not sampled: not a Dump PDF outside the hint
   folders, or read by an older version).

``verdict`` combines them. A book verdict makes the scanner read the file as a book (author and title from its name,
the format "book"; that also queues it for the ISBN lookup of Dump books) and the Dump propose the Books library; a
comic verdict of the catalogue keeps or sends it to Comics (or Manga). The reason is on the Dump card (``card``). The
existing rules come first: the hint folders and a series folder's extras, an artbook name, a magazine name
(``magazines.propose`` still sends an issue-like name to Magazines), a book the file's own evidence shows
(``organizer.evident_book``: the PDF edition of a Dump EPUB), and the user's library or format choice on the card
always wins (``follow_format``). Files in libraries are never sampled nor reclassified; nothing is rendered, only a
few pages' objects are walked.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from statistics import median

from sqlalchemy.orm import Session

from ..models import KIND_BOOK, KIND_COMIC, KIND_MANGA, Comic, IsbnCache, Library, OrganizeItem

TEXT_PAGE_CHARS = 800  # median characters of the sampled pages at or above this: a real text layer
# median image objects per sampled page at or above this: a magazine-like layout (pictures on every page)
IMAGE_HEAVY_PAGE = 3
SAMPLE_AT = (0.2, 0.5, 0.8)  # where the sampled pages lie in the file

# the Dump card's reason codes (frontend: components/DumpExtras.tsx)
REASON_TEXT = "text_pdf"  # text on its pages: a book
REASON_ISBN_BOOK = "isbn_book"  # the ISBN's catalogue record files it as a book
REASON_ISBN_COMIC = "isbn_comic"  # the ISBN's catalogue record files it as a comic or manga
REASON_CONFLICT = "conflict"  # 1.4: strong votes of different kinds (services/kind_evidence.py)
# 1.4: a decision of the other strong sources carries their name: "comicvine", "ai" (services/kind_evidence.py)

# Catalogue subjects and categories that file a book as a comic: BISAC "Comics & Graphic Novels" (Google Books
# categories, Open Library subjects) and its CGN codes, Library of Congress headings ("Comic books, strips, etc.",
# "Graphic novels"), the Polish National Library's ("Komiksy", "Powieść graficzna"), and common other names. Matched
# case-insensitively; a book ABOUT comics ("... History and criticism") is no comic, and a bare "comic" is not matched
# ("Comic fiction", "Comic novels" are humorous books).
COMIC_SUBJECTS = re.compile(
    r"\bcomics\b|comic books?|comic strips?|graphic novels?|\bcgn\d|\bkomiks|powie[sś][cć] graficzn|"
    r"powie[sś]ci graficzne|bandes? dessin[ée]es?|\bfumetti\b|\bhistorietas\b|\bmanhwa\b|\bmanhua\b|\bmanga\b",
    re.IGNORECASE)
MANGA_SUBJECTS = re.compile(r"\bmanga\b", re.IGNORECASE)
ABOUT_COMICS = re.compile(r"history and criticism|criticism|study and teaching|historia i krytyka|"
                          r"\bbibliograph|\bdictionar|encyclop", re.IGNORECASE)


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
    """A PDF in the Dump that no hint folder, series extras folder, file type or artbook word has decided
    (``content_kind`` says "comic" only because nothing else said anything)."""
    from .books import file_ext
    from .scanner import ATTACHMENT_DIRS, DUMP_KIND_FOLDERS, content_kind

    if library is None or not library.is_dump or file_ext(path.name) != ".pdf":
        return False
    try:
        parts = path.relative_to(library.path).parts
    except ValueError:
        return False
    if len(parts) > 1 and parts[0].lower() in DUMP_KIND_FOLDERS:
        return False  # Dump/Comics says "comic" as plainly as Dump/Books says "book"
    if any(part.lower() in ATTACHMENT_DIRS for part in parts[:-1]):
        return False  # a series folder's extra (a script, a bonus): it stays with its series (dump_extras.py)
    return content_kind(library, path) == "comic"


def _magazine_name(name: str) -> bool:
    from .books import file_stem
    from .magazines import parse

    return parse(file_stem(name), generic=True) is not None


def reads_as_book(chars: int | None, images: int | None, name: str) -> bool:
    """Whether a sampled Dump PDF (``measure``) reads like a book: a real text layer, not a magazine-like layout
    of many pictures per page, not a name that looks like a magazine issue."""
    if chars is None or images is None or chars < TEXT_PAGE_CHARS or images >= IMAGE_HEAVY_PAGE:
        return False
    return not _magazine_name(name)


def subjects_kind(subjects: list[str]) -> str | None:
    """"manga", "comic" or "book" from one catalogue record's subjects; None when it has none."""
    subjects = [s for s in subjects or [] if isinstance(s, str) and s.strip()]
    if not subjects:
        return None
    comic = [s for s in subjects if COMIC_SUBJECTS.search(s) and not ABOUT_COMICS.search(s)]
    if comic:
        return KIND_MANGA if any(MANGA_SUBJECTS.search(s) for s in comic) else KIND_COMIC
    return KIND_BOOK


def catalog_kind(db: Session, isbn: str | None) -> str | None:
    """What the catalogue answers already stored for ``isbn`` say: "manga" / "comic" when any record files it under
    comics (comics are often catalogued with general subjects too, so the specific one wins), "book" when the
    records have subjects and none of them is a comic's, None when nothing is stored or no record has subjects.
    Database only (``isbn_cache``, whatever its age: an old answer still says what the catalogue said)."""
    from .isbn_lookup import SOURCES

    if not isbn:
        return None
    kinds = []
    for source in SOURCES:
        row = db.get(IsbnCache, f"{source}:{isbn}")
        if row is None:
            continue
        try:
            payload = json.loads(row.payload)
        except ValueError:
            continue
        if isinstance(payload, dict) and not payload.get("none"):
            kinds.append(subjects_kind(payload.get("subjects") or []))
    for kind in (KIND_MANGA, KIND_COMIC, KIND_BOOK):
        if kind in kinds:
            return kind
    return None


def has_record(db: Session, isbn: str | None) -> bool:
    """1.4: a catalogue found a record of ``isbn`` (stored in ``isbn_cache``), with or without subjects."""
    from .isbn_lookup import SOURCES

    if not isbn:
        return False
    for source in SOURCES:
        row = db.get(IsbnCache, f"{source}:{isbn}")
        if row is None:
            continue
        try:
            payload = json.loads(row.payload)
        except ValueError:
            continue
        if isinstance(payload, dict) and not payload.get("none"):
            return True
    return False


def verdict(db: Session, comic: Comic, path: Path | None = None, *, isbn: str | None = None) \
        -> tuple[str | None, str | None]:
    """(kind, reason) for a Dump file outside the hint folders: 1.4: the strong votes that agree
    (``kind_evidence``: ComicVine, the ISBN's catalogue record, the AI) first, then, for a lone PDF, its text layer;
    (None, None) when nothing decides (or the file is not such a file, or the user locked its format): the other rules
    decide, as before. A conflict of strong votes decides nothing either (``REASON_CONFLICT``). ``isbn``: the ISBN to
    judge by (the scanner's, found before it is stored), else the comic's."""
    from .kind_evidence import decide
    from .library import locked_fields

    path = path or Path(comic.path)
    decision = decide(db, comic, path, isbn=isbn)
    if decision.conflict:
        return None, REASON_CONFLICT
    if decision.kind is not None:
        if decision.reason == "isbn":
            return decision.kind, REASON_ISBN_BOOK if decision.kind == KIND_BOOK else REASON_ISBN_COMIC
        return decision.kind, decision.reason
    if not wants_sample(comic.library, path) or "format" in locked_fields(comic):
        return None, None
    if reads_as_book(comic.pdf_page_chars, comic.pdf_page_images, path.name):
        return KIND_BOOK, REASON_TEXT
    return None, None


def scanned_as_book(db: Session, library: Library | None, path: Path, comic: Comic, pdf_text: str = "") -> bool:
    """The scanner: this Dump PDF, sampled just now, is read as a book. ``pdf_text``: its first pages' text, read
    anyway; an ISBN there counts before the scan stores it (so the scan and the proposal agree)."""
    if library is None or not library.is_dump:
        return False
    from .isbn import find_all

    found = None if comic.isbn else next(iter(find_all(pdf_text)), None)
    return verdict(db, comic, path, isbn=found)[0] == KIND_BOOK


def _edited(item: OrganizeItem) -> set[str]:
    return set(json.loads(item.edited_json or "[]"))


def follow_format(db: Session, item: OrganizeItem, comic: Comic | None = None) -> None:
    """The user's format on the card wins over a book proposal that rests only on ``verdict``: a comic format picked
    while the proposal goes to Books (and the library was not picked) sends it to Comics (Manga for a manga format),
    so the Books library does not turn the format back into "book" (``organizer.fit_format_to_library``)."""
    from ..models import FMT_ATTACHMENT, FMT_BOOK, FMT_MANGA, FMT_UNKNOWN
    from .organizer import evident_book, regular_libraries

    edited = _edited(item)
    if "format" not in edited or "library_id" in edited or not item.library_id \
            or item.format in (None, "", FMT_BOOK, FMT_ATTACHMENT, FMT_UNKNOWN):
        return
    library = db.get(Library, item.library_id)
    if library is None or library.kind != KIND_BOOK:
        return
    comic = comic or db.get(Comic, item.comic_id)
    if comic is None or verdict(db, comic)[0] != KIND_BOOK or evident_book(db, comic, item.format, owner_format=True):
        return
    want = KIND_MANGA if item.format == FMT_MANGA else KIND_COMIC
    libs = regular_libraries(db)
    target = next((lib for lib in libs if lib.kind == want), None) or next(
        (lib for lib in libs if lib.kind == KIND_COMIC), None)
    if target is not None:
        item.library_id = target.id


def card(db: Session, item: OrganizeItem | None, comic: Comic) -> str | None:
    """The Dump card's reason code (``REASON_*``) when the proposal goes where ``verdict`` sends it; None when the
    user chose the library or the format, or the proposal goes elsewhere (a magazine name, a sibling's lead).
    Database only."""
    if item is None or not item.library_id or (comic.pdf_page_chars is None and not comic.isbn):
        return None
    if _edited(item) & {"library_id", "format"}:
        return None
    library = db.get(Library, item.library_id)
    if library is None:
        return None
    kind, reason = verdict(db, comic)
    if kind == KIND_BOOK and library.kind == KIND_BOOK:
        return reason
    if kind in (KIND_COMIC, KIND_MANGA) and library.kind in (KIND_COMIC, KIND_MANGA):
        return reason
    return None
