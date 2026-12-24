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
2. **The pages** (``book_sign``). When the scanner opens such a PDF anyway (cover, language, ISBN), it samples a few
   pages spread over the file (``SAMPLE_AT``: front matter is thin, so never only the first pages) and stores the
   medians on the row (``Comic.pdf_page_chars``, ``Comic.pdf_page_images``, and "look" in ``Comic.kind_votes_json``;
   None = not sampled: not a Dump PDF outside the hint folders, or read by an older version). A book, strongest first:

   * ``TEXT_PAGE_CHARS`` characters a page or more, whatever pictures lie between them (a magazine has them too: a
     title of the list or of the user's Magazines library is asked for first, ``_known_issue``. A name that only looks
     like an issue's, "<some title> nr 12 (2023)", is a book's as well: the card asks);
   * ``SOME_TEXT`` or more, when no picture fills the page: a scanned comic with recognised lettering has text as well,
     but over a picture of the whole page;
   * less, or a picture of the whole page under it (a scan, with or without recognised text): the file is named the way
     book shops and book archives name theirs (``store_name``);
   * the same, and the pages are mostly white and have no colour (``PAPER_WHITE``, ``PAPER_COLOUR``): a scanned book.
     A comic page is coloured, a manga page grey. Neither counts for a scan named like an issue (``_issue_name``).

``verdict`` combines them. A book verdict makes the scanner read the file as a book (author and title from its name,
the format "book"; that also queues it for the ISBN lookup of Dump books) and the Dump propose the Books library; a
comic verdict of the catalogue keeps or sends it to Comics (or Manga). The reason is on the Dump card (``card``). The
existing rules come first: the hint folders and a series folder's extras, a magazine name
(``magazines.propose`` still sends an issue-like name to Magazines), a book the file's own evidence shows
(``organizer.evident_book``: the PDF edition of a Dump EPUB), and the user's library or format choice on the card
always wins (``follow_format``). An artbook name decides where nothing here does: "The Japanese Art of ..." full of text
is a book. Files in libraries are never sampled nor reclassified. The objects of a few pages are
walked; only a scan whose name says nothing has these pages drawn, very small, from the file already open.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from statistics import median
from typing import NamedTuple

from sqlalchemy.orm import Session, object_session

from ..models import KIND_ARTBOOK, KIND_BOOK, KIND_COMIC, KIND_MANGA, Comic, IsbnCache, Library, OrganizeItem

TEXT_PAGE_CHARS = 800  # median characters of the sampled pages at or above this: a real text layer
SOME_TEXT = 200  # from here on there is text on the page: a book's, unless it lies over a picture of the whole page
PICTURE_FILLS = 80  # per cent of the page covered by pictures from which "a picture of the whole page"
PAPER_WHITE = 70  # per cent of near-white pixels of a scanned page of text, at least
PAPER_COLOUR = 15  # and per cent of clearly coloured ones, at most
SAMPLE_AT = (0.2, 0.5, 0.8)  # where the sampled pages lie in the file

# the Dump card's reason codes (frontend: components/DumpExtras.tsx)
REASON_TEXT = "text_pdf"  # text on its pages: a book
REASON_STORE = "store_name"  # named like a book shop's or a book archive's file: a book
REASON_PAPER = "paper_pages"  # white pages without colour: a scanned book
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


class Sample(NamedTuple):
    chars: int | None = None  # median characters of the sampled pages
    images: int | None = None  # median image objects
    picture: int | None = None  # median per cent of the page its pictures cover


def sample(container) -> Sample:
    """The medians of the sampled pages of an open ``archive.PdfContainer``; all None when none could be read."""
    found = [layout for index in sample_pages(container.page_count())
             if (layout := container.page_layout(index)) is not None]
    if not found:
        return Sample()
    return Sample(int(median(c for c, _, _ in found)), int(median(i for _, i, _ in found)),
                  round(100 * median(p for _, _, p in found)))


def measure(container) -> tuple[int | None, int | None]:
    """(median characters, median image objects) of the sampled pages."""
    return sample(container)[:2]


def look(container, name: str, found: Sample) -> dict | None:
    """What ``book_sign`` needs beyond the text layer, in per cent: {"picture"} and, only for a scan (``_scan``) whose
    name says nothing, {"white", "colour"} of its sampled pages, drawn small from the open file."""
    if found.chars is None:
        return None
    out = {"picture": found.picture}
    if _scan(found.chars, found.picture) and not store_name(name) and not _issue_name(name, found.chars):
        drawn = [seen for index in sample_pages(container.page_count())
                 if (seen := container.page_look(index)) is not None]
        if drawn:
            out["white"] = round(100 * median(w for w, _ in drawn))
            out["colour"] = round(100 * median(c for _, c in drawn))
    return out


def wants_sample(library: Library | None, path: Path) -> bool:
    """A PDF in the Dump that no hint folder, series extras folder or file type has decided (``content_kind`` says
    "comic" only because nothing else said anything, or "artbook" by a word of the name: a book full of text may
    have it too)."""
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
    return content_kind(library, path) in (KIND_COMIC, KIND_ARTBOOK)


def _scan(chars: int, picture: int | None) -> bool:
    """Pages that are pictures: (almost) without text, or with some text over a picture of the whole page."""
    return chars < SOME_TEXT or (chars < TEXT_PAGE_CHARS and picture is not None and picture >= PICTURE_FILLS)


def pictures_only(comic: Comic) -> bool | None:
    """A PDF whose sampled pages have (almost) no text; None: not a sampled PDF, not known."""
    return None if comic.pdf_page_chars is None else comic.pdf_page_chars < SOME_TEXT


def _issue_name(name: str, chars: int) -> bool:
    """A magazine issue's name ("#7" on pages of pictures is a comic's number)."""
    from .magazines import issue_name

    return issue_name(name, pictures=chars < SOME_TEXT)


# a comic says so in its name: an issue or volume number, or the word itself
_COMIC_NAME = re.compile(r"#\s?\d|\bv\d{1,3}\b|\bvol(?:ume)?\b|\bcomics?\b|\bgraphic novel|\bmanga\b|\bkomiks", re.I)
_BOOK_ARCHIVES = re.compile(r"(?<![a-z])(?:z-?lib(?:rary)?|anna[\W_]?s[\W_]archive|libgen)(?![a-z])", re.I)


def store_name(name: str) -> bool:
    """A file named the way book shops ("title-words-author-shop", ``shop_suffixes``) and book archives ("Title --
    Author -- Publisher -- number") name theirs. Archives keep comics too: not a name that says comic."""
    from .books import _annas_archive, file_stem, read_slug

    stem = file_stem(name)
    if _COMIC_NAME.search(stem):
        return False
    slug = read_slug(re.sub(r"\.(?:pl|com)(?=\s*(?:\(\d+\))?$)", "", stem.lower()))
    return bool((slug and slug["shop"]) or _BOOK_ARCHIVES.search(stem)) or _annas_archive(stem) is not None


def _known_issue(comic: Comic, name: str) -> bool:
    """An issue or a special of a title of the list or of the user's Magazines library: it goes there."""
    from . import magazines
    from .books import file_stem

    return magazines.parse(file_stem(name), own=magazines.library_titles(object_session(comic))) is not None


def book_sign(comic: Comic, name: str) -> str | None:
    """What makes a sampled Dump PDF a book (``REASON_TEXT``, ``REASON_STORE``, ``REASON_PAPER``; the module text), None
    when nothing does, for an issue of a known magazine, and for a scan whose name looks like an issue's."""
    from .kind_evidence import stored

    chars = comic.pdf_page_chars
    if chars is None or _known_issue(comic, name):
        return None
    seen = stored(comic).get("look")
    seen = seen if isinstance(seen, dict) else {}
    if chars >= TEXT_PAGE_CHARS \
            or (chars >= SOME_TEXT and seen.get("picture") is not None and seen["picture"] < PICTURE_FILLS):
        return REASON_TEXT
    if _issue_name(name, chars):
        return None
    if store_name(name):
        return REASON_STORE
    if seen.get("white") is not None and seen["white"] >= PAPER_WHITE and seen.get("colour", 100) <= PAPER_COLOUR:
        return REASON_PAPER
    return None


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
    from .scanner import content_kind

    if content_kind(comic.library, path) == KIND_ARTBOOK and (comic.pdf_page_chars or 0) < TEXT_PAGE_CHARS:
        return None, None  # "The Art of ...", and not full of text: the name decides
    sign = book_sign(comic, path.name)
    return (KIND_BOOK, sign) if sign else (None, None)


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
