"""Dump -> library workflow.

1. Files land in the Dump folder (copied by hand or uploaded in the app).
2. The app scans them and *proposes* a place: target library (comics/manga),
   publisher, series, number, year, format -> destination path.
3. The user reviews/edits the proposal and accepts it.
4. Only then the file (with its sidecar) is moved into the library.
"""

import contextvars
import hashlib
import json
import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, contains_eager, defer

from .. import audit, iostats, settings_store
from ..models import (
    LIBRARY_IN_PLACE,
    utcnow,
    VOLUME_FORMATS,
    KIND_MANGA,
    KIND_ARTBOOK,
    KIND_BOOK,
    KIND_MAGAZINE,
    FMT_BOOK,
    FMT_ANNUAL,
    FMT_ISSUE,
    FMT_MANGA,
    FMT_ATTACHMENT,
    FMT_STORY_ARC,
    FMT_OMNIBUS,
    FMT_TPB,
    FMT_UNKNOWN,
    KIND_COMIC,
    Comic,
    ComicHash,
    Library,
    OrganizeItem,
    Series,
)
from . import hashes, images, library_disk, number_range, safe_move
from .db_statistics import of_libraries
from .filename_parser import bare_line, number_value, parse_filename, series_key, split_collection_line, split_omnibus
from .publisher_list import is_non_publisher
from .series_names import NAMED_KINDS
from .formats import (OMNIBUS_MIN_PAGES, collection_line, evident_class, format_class, is_story_arc_name, manga_format,
                      name_format, own_format)
from .library import (assign_series, cleanup_empty_series, default_direction, forget_manga, lock, locked_fields,
                      looks_like_manga, note_rename, read_as_manga, save_sidecar, settle_collected)

log = logging.getLogger(__name__)

EDITABLE = ("library_id", "publisher", "series", "number", "year", "format", "title", "run_year", "book_type",
            "author",  # 0.56: "author" (a book's author(s), ";" between people)
            "universe")  # 0.79: a book's universe (services/book_universes.py)
RUN_OWN = "run_own"  # 0.44: marker in ``edited_json``: the run (its start year) is a series of its own
RUN_INFO = "run_info"  # 0.66: an AI split's information about the run (``OrganizeItem.run_info_json``; services/run_info.py)
# 0.44: "run_year" (the frame's start year) is edited for the frame's members only (``PATCH /dump/frame``): never
# a series lead, so a new file of another run never takes it
# Volumes of one series settle together ("Dragon Ball Super v01" ... "v20" waiting in Dump): these fields follow
# the volume the user edited, else the series already in a library, else any volume that looks like manga.
# Number, year and title stay per volume; a publisher only fills an empty one, unless the user typed it.
SHARED = ("library_id", "format", "publisher", "series", "universe")  # 0.79: "universe" (books)
FORMAT_LABEL = {"tpb": "TPB", "omnibus": "Omnibus", "story_arc": "Story Arc", "one_shot": "One-Shot", "issue": "", "unknown": "", "manga": "",
                "annual": "",  # 1.7: "Annual" is part of an annual's series name already
                "book": "", "artbook": ""}
UNKNOWN_PUBLISHER = "Unknown Publisher"
WRONG_LIBRARY_KIND = "This library cannot hold this file type"
IN_TRASH = "This file is in the trash; restore it first"
GONE = "File disappeared from Dump"
CHOOSE_LIBRARY = "Choose a target library."
LIBRARY_OFF = "The library this file was to go to is switched off: choose another one, or switch it on (Admin → Libraries)"
# 0.28: every book lives in the Books library. A book goes elsewhere only when the user confirms it.
BOOK_NEEDS_CONFIRM = "This file is a book: books go to the Books library. Put it in this library anyway?"
BOOK_NOT_CONFIRMED = ("This file is a book and was set to go to a library that is not for books: choose the Books "
                      "library, or choose this library again and confirm")
AI_PUBLISHER = "publisher_ai"  # 0.43: marker in OrganizeItem.edited_json (services/dump_publishers.AI_PUBLISHER)
# 0.55: marker in ``edited_json``: the book type was proposed by the frame AI (``ai_frames``), not picked by the
# user; the key of such a change is BOOK_TYPE_AI (never over the user's pick, "book_type" in ``edited_json``)
BOOK_TYPE_AI = "book_type_ai"
# marker "ai:<field>" in ``edited_json``: the edited value is the AI's (an applied frame answer or split), nobody typed it
AI_VALUE = "ai:"
KEEP_LIBRARY = "keep_library"  # marker in OrganizeItem.edited_json: the user confirmed a book's non-book library
# 0.64 (two different runs of one name): marker in ``edited_json``: the proposal's year is the frame AI's
# (an applied AI answer), not the user's nor the file's. The user's own year edit removes it (``update_item``).
YEAR_AI = "year_ai"
AI_YEAR_SPREAD = 3  # run_check.SPREAD_YEARS: AI-only years of one frame further apart than this are no run evidence


def regular_libraries(db: Session) -> list[Library]:
    """Libraries a Dump comic or book may go to: switched on, not the Dump, never in place (nothing is added to such
    a folder), and never an audiobook library (audiobooks have their own intake, services/audiobooks.py)."""
    return list(db.scalars(select(Library).where(Library.is_dump.is_(False), Library.enabled.is_(True),
                                                 Library.mode != LIBRARY_IN_PLACE,
                                                 Library.kind.not_in(("audiobook", "video", "podcast", "article",
                                                                                 "watch_later")))
                           .order_by(Library.sort_order, Library.id)))


def dump_files_for(db: Session, library: Library) -> list[int]:
    """Comic ids of the Dump files proposed for this library (those that wait for their accept job stay as they are)."""
    return list(db.scalars(select(Comic.id).join(OrganizeItem, OrganizeItem.comic_id == Comic.id)
                           .join(Library, Library.id == Comic.library_id)
                           .where(OrganizeItem.library_id == library.id, OrganizeItem.status.in_(("proposed", "error")),
                                  Library.is_dump.is_(True), Comic.trashed.is_(False)).order_by(Comic.id)))


def dump_library(db: Session) -> Library | None:
    return db.scalar(select(Library).where(Library.is_dump.is_(True)))


def proposed_kind(db: Session, comic: Comic) -> str:
    from .scanner import content_kind

    kind = content_kind(comic.library, Path(comic.path))
    if kind == KIND_MAGAZINE:  # everything in Dump/Magazines is a magazine
        return KIND_MAGAZINE
    from .text_pdf import verdict

    # 1.3: a lone Dump PDF: the ISBN's catalogue record, else its text layer (services/text_pdf.py); a book the
    # file's own evidence shows stays one. 1.4: the strong votes of ComicVine, the catalogue and the AI first, for
    # PDFs, EPUBs and comic archives outside the hint folders (services/kind_evidence.py)
    said = verdict(db, comic)[0]
    # an artbook's format is "book" too since 0.28: kind first. "The Art of ..." in the name decides when nothing
    # strong says otherwise; a PDF full of text is a book whatever its name says
    if comic.format == "artbook" or (kind == "artbook" and said is None):
        return "artbook"
    if said in (KIND_COMIC, KIND_MANGA) and not evident_book(db, comic, FMT_BOOK):
        return KIND_MANGA if said == KIND_MANGA or looks_like_manga(db, comic) else "comic"
    if said == KIND_BOOK:
        return "book"
    if said in (KIND_ARTBOOK, KIND_MAGAZINE):
        return said
    if comic.format == "book" or kind == "book" or evident_book(db, comic):
        return "book"
    return KIND_MANGA if looks_like_manga(db, comic) else "comic"


def books_library(db: Session) -> Library | None:
    """The Books library a book goes to: the first switched-on one in the libraries' order (the one the Dump
    proposes), or None."""
    return next((lib for lib in regular_libraries(db) if lib.kind == KIND_BOOK), None)


def _book_only_ext(ext: str) -> bool:
    """MOBI, AZW3, FB2, DJVU, ...: a file type only books have (EPUB and PDF can be comics too)."""
    from .archive import COMIC_EXTS
    from .books import BOOK_EXTS

    return ext in BOOK_EXTS - COMIC_EXTS


def _dump_kind(comic: Comic) -> str | None:
    from .scanner import content_kind

    return content_kind(comic.library, Path(comic.path)) if comic.library is not None and comic.library.is_dump else None


def evident_book(db: Session, comic: Comic, fmt: str | None = None, *, owner_format: bool = False,
                 _seen: set[int] | None = None) -> bool:
    """Whether a file is evidently a book (every book lives in the Books library), from the
    file's own evidence, never from the format "book" alone where artbooks have it too (Artbooks, an artbook
    in the Dump):
    * a type only e-books have (MOBI, AZW3, FB2, DJVU, ...);
    * an EPUB the Dump reads as a book (not in Dump/Comics, Dump/Manga or Dump/Artbooks), or an EPUB or PDF
      with the format "book" in Comics or Manga (0.26 and older filed such books there);
    * a file the user set to "book" in the Dump (``owner_format``), unless it is an artbook;
    * a PDF next to an evident book of the same name (the PDF edition of an EPUB).
    ``fmt``: the format to judge (a Dump proposal's), else the comic's."""
    fmt = fmt or comic.format
    ext = comic.file_ext or ""
    if comic.file_role == "attachment" or fmt == FMT_ATTACHMENT:
        return False
    if _book_only_ext(ext):
        return True
    library = comic.library
    if library is None:
        return False
    if library.is_dump:
        kind = _dump_kind(comic)
        from .books import BOOK_ARCHIVE_EXTS

        if kind == KIND_BOOK and ext in {".epub", ".kepub", ".pdf"} | BOOK_ARCHIVE_EXTS:
            from .kind_evidence import contested, hint_folder

            # an EPUB outside the comic hint folders, anything in Dump/Books (0.51: a CBZ book too); 1.4: an EPUB the
            # strong votes call a comic, or argue about, is no evident book (services/kind_evidence.py)
            if hint_folder(library, Path(comic.path)) is not None or not contested(db, comic):
                return True
        if kind == KIND_ARTBOOK:
            return False
        if owner_format and fmt == FMT_BOOK:
            return True
    elif library.kind in (KIND_COMIC, KIND_MANGA):
        if fmt == FMT_BOOK:
            return True
    else:
        return library.kind == KIND_BOOK and fmt == FMT_BOOK
    if ext == ".pdf":
        return _pdf_with_book(db, comic, _seen or set())
    return False


def _pdf_with_book(db: Session, comic: Comic, seen: set[int]) -> bool:
    """A PDF whose same-named sibling in the folder (another type) is an evident book: one book, two formats."""
    from .books import file_stem

    seen = seen | {comic.id}
    folder, stem = str(Path(comic.path).parent), file_stem(comic.file_name).casefold()
    rows = db.scalars(select(Comic).where(Comic.library_id == comic.library_id, Comic.missing.is_(False),
                                          Comic.trashed.is_(False), Comic.id.not_in(seen),
                                          Comic.path.like(folder.replace("%", "_") + "/%")))
    for other in rows:
        if str(Path(other.path).parent) != folder or file_stem(other.file_name).casefold() != stem:
            continue
        if other.file_ext != ".pdf" and evident_book(db, other, _seen=seen):
            return True
    return False


def item_is_book(db: Session, item: OrganizeItem, comic: Comic | None = None, fmt: str | None = None) -> bool:
    """A Dump proposal that is evidently a book (``evident_book`` with the proposal's format)."""
    comic = comic or db.get(Comic, item.comic_id)
    if comic is None:
        return False
    edited = set(json.loads(item.edited_json or "[]"))
    return evident_book(db, comic, fmt or item.format, owner_format="format" in edited)


def book_target_needs_confirm(db: Session, item: OrganizeItem, changes: dict) -> bool:
    """A Dump edit that sends an evident book to a library other than Books (without ``keep_library``): the
    user has to confirm it first (the API answers 428 with BOOK_NEEDS_CONFIRM)."""
    if changes.get(KEEP_LIBRARY) or "library_id" not in changes or books_library(db) is None:
        return False
    library = db.get(Library, changes["library_id"]) if changes["library_id"] else None
    if library is None or library.is_dump or library.kind in (KIND_BOOK, KIND_MAGAZINE):  # an e-book magazine issue
        return False
    return item_is_book(db, item, fmt=changes.get("format"))


def check_dump_edit(db: Session, item: OrganizeItem, changes: dict) -> None:
    """A Dump edit checked before it is stored (0.28): the format must be one the target library holds ("book"
    on a file going to Comics or Manga is allowed: it sends the file to Books), ValueError otherwise; an evident
    book sent to another library than Books needs the user's confirmation (BookNeedsConfirm)."""
    library = db.get(Library, changes["library_id"]) if changes.get("library_id") else \
        (db.get(Library, item.library_id) if item.library_id else None)
    fmt = changes.get("format")
    if not (fmt == FMT_BOOK and library is not None and library.kind in (KIND_COMIC, KIND_MANGA)
            and "library_id" not in changes):
        check_format_for_library(library, fmt, item.format)
    if book_target_needs_confirm(db, item, changes):
        raise BookNeedsConfirm(BOOK_NEEDS_CONFIRM)


class BookNeedsConfirm(ValueError):
    """An evident book is being sent to a library other than Books: the API answers 428, the UI asks."""


def check_format_for_library(library: Library | None, fmt: str | None, current: str | None = None) -> None:
    """A format the library's kind does not offer (a TPB in Books, "book" in Comics, a story arc in Manga): a
    ValueError with the reason. The comic's ``current`` format may stay as it is."""
    from ..models import formats_for_kind

    if library is None or library.is_dump or fmt is None or fmt == current:
        return
    if fmt not in formats_for_kind(library.kind):
        if library.kind in (KIND_BOOK, KIND_ARTBOOK):
            raise ValueError(FORMAT_ONLY_BOOK)
        raise ValueError(FORMAT_NOT_HERE)


FORMAT_ONLY_BOOK = "Books and artbooks have only the format Book"
FORMAT_NOT_HERE = "This format is not used in this library"


def _safe_component(text: str, reserve: int = 0) -> str:
    """One path-safe folder or file-name part: at most 120 characters and, whatever the script, at most
    NAME_MAX_BYTES - ``reserve`` UTF-8 bytes (120 Japanese characters are 360 bytes: ENAMETOOLONG on
    many NAS file systems).
    ``reserve``: what the name still gets (an extension, " (n)", the sidecar's suffix)."""
    from .safe_move import NAME_MAX_BYTES, fit_name

    text = text.replace(":", " -").replace("/", "-").replace("\\", "-")
    text = re.sub(r'[*?"<>|\x00-\x1f]', "", text)
    text = re.sub(r"\s+", " ", text).strip().rstrip(". ")
    # a leading dot makes a hidden folder or file the scanner and the watcher skip (".hack//Sign")
    text = text.lstrip(". ")
    text = text[:120].rstrip(". ")
    return fit_name(text, "", limit=NAME_MAX_BYTES - reserve) if text else "_"


def safe_folder(text: str) -> str:
    """One folder name (``_safe_component``) the scans go into (``scanner.seen_folder``)."""
    from .scanner import seen_folder

    return seen_folder(_safe_component(text))


def safe_file_name(stem: str, ext: str) -> str:
    """A file name from a template: the stem fits with the extension, a " (n)" for a taken name and the sidecar's
    suffix in NAME_MAX_BYTES."""
    from .safe_move import SUFFIX_ROOM, file_name_limit, fit_name

    return fit_name(_safe_component(stem), ext, limit=file_name_limit() - SUFFIX_ROOM)


def format_number(number: str | None, fmt: str, kind: str, padding: int, last: str | None = None) -> str:
    """"#007", "Vol. 07", a manga chapter "Ch. 007"; ``last``: the file holds a range ("Ch. 001-010"). The parser
    reads every one of them back as what it is."""
    if not number:
        return ""
    if fmt in VOLUME_FORMATS or kind == KIND_MANGA and fmt != FMT_ISSUE:
        mark, padding = "Vol. ", 2
    else:
        mark = "Ch. " if kind == KIND_MANGA else "#"

    def padded(n: str) -> str:
        m = re.match(r"^(\d+)(.*)$", n.strip())
        return m.group(1).zfill(padding) + m.group(2) if m else n.strip()

    return mark + padded(number) + (f"-{padded(last)}" if last else "")


def render_template(template: str, values: dict[str, str]) -> str:
    out = template
    for key, value in values.items():
        out = out.replace("{" + key + "}", value or "")
    out = re.sub(r"\(\s*\)|\[\s*\]", "", out)
    out = re.sub(r"\s+", " ", out)
    return out.strip(" -_")


def build_destination(db: Session, item: OrganizeItem, comic: Comic) -> Path | None:
    library = db.get(Library, item.library_id) if item.library_id else None
    if library is None or library.is_dump:
        return None
    if library.kind == KIND_MAGAZINE:  # <Title>/<Year>/<Title> <NNN> (<YYYY-MM>).<ext>
        from .magazines import destination

        return destination(library, item, comic, db)
    if library.kind == KIND_BOOK:  # 0.64: another format of a library book goes next to it (services/dump_books.py)
        from .dump_books import destination

        if (beside := destination(db, item, comic)) is not None:
            return beside
        if comic.format == FMT_ATTACHMENT:  # a Dump book's attachment goes where that book goes
            from .dump_attachments import destination as with_book

            if (beside := with_book(db, item, comic)) is not None:
                return beside
    s = settings_store.all_settings(db)
    if library.kind == KIND_BOOK:  # 0.70: books by author (services/book_folders.py), never by publisher
        from .book_folders import first_author, folder_parts, same_title_folder

        author = first_author(db, comic, item.author)
        from .dump_books import group_file_name

        if (beside := same_title_folder(db, library.id, item.series, item.title, author)) is not None:
            # another format of a library book of its title: next to it
            return beside / (group_file_name(db, item, comic) or comic.file_name)
        parts = folder_parts(db, author=author, series=item.series, title=item.title or item.series, year=item.year,
                             publisher=item.publisher)
        return Path(library.path, *parts, group_file_name(db, item, comic) or comic.file_name)
    # 1.3: a file that joins a library series goes to that series' folder: the template filled with the series' own
    # name and publisher, as "Tidy up folders" files it (a proposal named "Example Hero" for "The Example Hero" never
    # makes a second folder); the proposal's values only for a new series
    joined = _joined_series(db, item, comic)
    from . import run_match

    # a decided new run: the run's series is named like the title, not like the edition's line
    series_name = joined.name if joined is not None else run_match.new_series_name(item) or item.series
    publisher = (joined.publisher.name if joined is not None and joined.publisher is not None
                 and joined.publisher.name.strip().lower() != UNKNOWN_PUBLISHER.lower() else None) or item.publisher
    # Names are made path-safe before templating: "Batman/Superman" is one folder, not two.
    values = {
        "publisher": _safe_component(publisher or UNKNOWN_PUBLISHER),
        "series": _safe_component(series_name or "Unknown Series"),
        "year": str(item.year) if item.year else "",
        "number": format_number(item.number, item.format, library.kind, int(s["issue_padding"] or 3),
                                comic.number_last if item.number == comic.number else None),
        "format": FORMAT_LABEL.get(item.format, ""),
        "title": _safe_component(item.title) if item.title else "",
    }
    folder = render_template(s["folder_template"], values)
    folder_parts = [safe_folder(p) for p in folder.split("/") if p.strip()]
    if s.get("rename_files"):
        template = s["file_template_manga"] if library.kind == KIND_MANGA else s["file_template_comic"]
        name = safe_file_name(render_template(template, values), comic.file_ext)
    else:
        name = comic.file_name  # original name: often carries Vol./edition/scan details
    return Path(library.path, *folder_parts, name)


def _joined_series(db: Session, item: OrganizeItem, comic: Comic) -> Series | None:
    """The library series a Dump file joins on accept (``existing_series`` with the accept's own target), or None.
    The proposal and the accept ask the same, so the folder shown is the folder used."""
    if not (item.series or "").strip():
        return None
    with db.no_autoflush:
        found = existing_series(db, item, comic, target=accept_target(db, item, comic))
    return db.get(Series, found["id"]) if found and found.get("joins") else None


def _key_of(item: OrganizeItem | None, comic: Comic) -> str:
    return series_key((item.series if item else "") or comic.series_name or Path(comic.file_name).stem)


def item_series_key(db: Session, item: OrganizeItem) -> str | None:
    """The stored ``OrganizeItem.series_key`` (0.32): ``_key_of`` of the proposal (the flush hook in models.py)."""
    if item.series:
        return series_key(item.series) or ""
    comic = item.__dict__.get("comic") or (db.get(Comic, item.comic_id) if item.comic_id else None)
    return _key_of(item, comic) if comic is not None else None


def _dump_siblings(db: Session, comic: Comic, keys: set[str], *,
                   accepted: bool = False) -> list[tuple[OrganizeItem, Comic]]:
    """Other proposals waiting in Dump whose series has one of ``keys``. Not the accepted ones ("queued", hidden
    from the list while their job waits its turn): what the user accepted is what moves. Not the ones waiting
    for the trash either (the Dump list hides them).
    0.32: filtered in SQL by the stored series key (before: every proposal read every proposal of
    the Dump, several times, so a large batch of new files was very slow). Proposals changed in this session
    and not written yet are taken from the session as they are now.
    0.45: ``accepted`` also lists the accepted ones still waiting to move ("queued"): an accept files a file
    into the run its frame showed, and the frame held the files accepted with it (before: the
    TPBs of one run accepted together were filed one by one, each without the others, into four series)."""
    from .dump_actions import pending_trash

    keys = {k for k in keys if k}
    if not keys:
        return []
    trashing = pending_trash(db)
    hidden = ["applied"] if accepted else ["applied", "queued"]
    live = (OrganizeItem.comic_id != comic.id, OrganizeItem.status.not_in(hidden),
            Comic.missing.is_(False), Comic.trashed.is_(False))
    with db.no_autoflush:
        # contains_eager: the item's comic comes from the explicit join (0.34: the joined load of OrganizeItem.comic
        # added a second copy of every comic column to the query)
        # the list of its pages (most of a comic's row) says nothing here: read only for a file that is asked for it
        rows = db.execute(select(OrganizeItem, Comic).join(Comic, Comic.id == OrganizeItem.comic_id)
                          .options(contains_eager(OrganizeItem.comic).defer(Comic.pages_json), defer(Comic.pages_json))
                          .where(or_(OrganizeItem.series_key.in_(sorted(keys)), OrganizeItem.series_key.is_(None)),
                                 *live)).all()
    found = {it.id: (it, c) for it, c in rows}
    for obj in [*db.new, *db.dirty]:  # not flushed yet: the stored key may be another one
        if isinstance(obj, OrganizeItem) and obj.id not in found and obj.comic_id != comic.id \
                and obj.status not in hidden:
            other = obj.__dict__.get("comic") or db.get(Comic, obj.comic_id)
            if other is not None and not other.missing and not other.trashed:
                found[obj.id or -other.id] = (obj, other)
    return [(it, c) for it, c in found.values() if c.id not in trashing and _key_of(it, c) in keys]


def unproposed_dump_query(db: Session):
    """Dump files (not gone, not in the trash) without a proposal yet: the Dump list shows them as "analysing"
    while the ``dump_analyze`` job proposes them (0.32)."""
    dump_ids = select(Library.id).where(Library.is_dump.is_(True))
    return (select(Comic.id).where(of_libraries(db, dump_ids), Comic.missing.is_(False),
                                   Comic.trashed.is_(False),
                                   ~select(OrganizeItem.id).where(OrganizeItem.comic_id == Comic.id).exists())
            .order_by(Comic.id))


def reproposal_ids(db: Session, comic_ids, *, changed: bool = False) -> list[int]:
    """``changed``: the comics are files the watcher read or found gone (a watcher batch),
    not accepts: the Dump ones among them are proposed again too, and the key of a new file's name counts (it has
    no proposal and no series key stored yet).
    0.46: the Dump files whose proposal may change because these comics left the Dump (an accept burst),
    instead of a full ``dump_analyze`` pass (a full pass held the main lane for minutes per burst while few
    proposals changed). What ``propose`` reads that an accept changes:
    * ``series_lead`` / ``_share_publisher`` / the frame (``frame_siblings``): files and library series of the same
      series key: the accepted items' keys and the keys of the series they landed in (a renamed series keeps its
      old key);
    * ``refresh_destination``: ``library_match`` (a Dump file with the bytes, an older version's bytes or the pages
      of an accepted comic: its full/content hash and ``comic_hashes``), and "a file with this name already exists"
      (a Dump file whose destination is an accepted comic's new path);
    * files without a proposal yet.
    Not affected: ``dump_publishers.remembered`` (keyed by library + series key + language + the run's start year,
    answers are not changed by an accept), publisher aliases, and frames that only share a publisher
    (``_share_publisher`` shares within a frame, never across series)."""
    from .filename_parser import series_key as key_of

    ids = sorted({int(i) for i in comic_ids})
    dump = dump_library(db)
    if dump is None:
        return []
    keys: set[str] = set()
    fulls: set[str] = set()
    pages: set[str] = set()
    paths: set[str] = set()
    for chunk in (ids[i:i + 500] for i in range(0, len(ids), 500)):
        for key, in db.execute(select(OrganizeItem.series_key).where(OrganizeItem.comic_id.in_(chunk))):
            if key:
                keys.add(key)
        for comic in db.execute(select(Comic.full_hash, Comic.content_hash, Comic.path, Comic.series_name,
                                       Comic.file_name, Series.key).outerjoin(Series, Series.id == Comic.series_id)
                                .where(Comic.id.in_(chunk))):
            fulls.add(comic.full_hash or "")
            pages.add(comic.content_hash or "")
            paths.add(comic.path)
            if comic.key:
                keys.add(comic.key.split("@", 1)[0])
            if comic.series_name and (k := key_of(comic.series_name)):
                keys.add(k)
            elif changed and comic.file_name and (k := key_of(Path(comic.file_name).stem)):
                keys.add(k)  # ``_key_of`` of a file without a series name
        for kind, value in db.execute(select(ComicHash.kind, ComicHash.hash).where(ComicHash.comic_id.in_(chunk))):
            (fulls if kind == "sha256" else pages).add(value)
    fulls.discard("")
    pages.discard("")
    keys.discard("")
    live = (Comic.library_id == dump.id, Comic.missing.is_(False), Comic.trashed.is_(False))
    out: set[int] = set(db.scalars(unproposed_dump_query(db)))
    waiting = OrganizeItem.status.in_(("proposed", "error", "new"))
    for chunk in _chunks(sorted(keys)):
        out |= set(db.scalars(select(Comic.id).join(OrganizeItem, OrganizeItem.comic_id == Comic.id)
                              .where(*live, waiting, OrganizeItem.series_key.in_(chunk))))
    for chunk in _chunks(sorted(fulls)):
        out |= set(db.scalars(select(Comic.id).where(*live, Comic.full_hash.in_(chunk))))
    for chunk in _chunks(sorted(pages)):
        out |= set(db.scalars(select(Comic.id).where(*live, Comic.content_hash.in_(chunk))))
    for chunk in _chunks(sorted(paths)):
        out |= set(db.scalars(select(Comic.id).join(OrganizeItem, OrganizeItem.comic_id == Comic.id)
                              .where(*live, waiting, OrganizeItem.dest_path.in_(chunk))))
    if changed:  # a book's folder names a cycle by what else it holds (services/dump_book_folders.py)
        from .dump_book_folders import folder_mates

        out |= folder_mates(db, dump, paths)
        from .book_titles import cycle_mates

        out |= cycle_mates(db, dump, ids)
    out -= set(ids)
    if changed:  # the changed Dump files themselves (a file copied over keeps its row and its old proposal)
        for chunk in _chunks(ids):
            out |= set(db.scalars(select(Comic.id).where(*live, Comic.id.in_(chunk))))
    return sorted(out)


def _chunks(values: list, size: int = 500):
    return (values[i:i + size] for i in range(0, len(values), size))


def backfill_series_keys(db: Session) -> int:
    """0.32, at every start (a quick query when there is nothing to do): proposals written by older versions get
    their stored series key."""
    items = list(db.scalars(select(OrganizeItem).where(OrganizeItem.series_key.is_(None))))
    for item in items:
        item.series_key = item_series_key(db, item)
    return len(items)


def _as_library(item: OrganizeItem, library_id: int | None):
    """The proposal as if it went to ``library_id`` (nothing is written): which frame it would be in there."""
    from types import SimpleNamespace

    return SimpleNamespace(library_id=library_id, series=item.series, number=item.number, year=item.year,
                           format=item.format, title=item.title, run_year=item.run_year,
                           edited_json=item.edited_json)  # 0.64.1: ai_only_year reads it


def frame_siblings(db: Session, item: OrganizeItem, comic: Comic, *, library_id: int | None = None) \
        -> list[tuple[OrganizeItem, Comic]]:
    """The other files of the frame the Dump page shows this file in: exactly the partition of
    ``dump_group_keys`` (target library + series key + language + run). Shared edits, a series lead and a
    publisher only ever travel inside it, so an English and a Polish copy of one series, or two runs of one name,
    never change each other (a publisher edit of the EN frame reached the PL copy).
    ``library_id``: the frame the file would be in in that library (a new file whose library is still open).
    A book frame (``dump_book_frames``) may hold files of other series keys (another format, a quality
    version, an attachment); they are not siblings here: a series lead, a shared publisher or a card's shared edit
    stays within the series key (an attachment never takes a book's format), the frame editor names its members."""
    key = _key_of(item, comic)
    if not key:
        return []
    candidates = _dump_siblings(db, comic, {key})
    if not candidates:
        return []
    me = item if library_id is None else _as_library(item, library_id)
    with db.no_autoflush:
        groups = dump_group_keys(db, [(me, comic), *candidates])
    mine = groups[comic.id]
    return [(it, c) for it, c in candidates if groups.get(c.id) == mine]


def dump_series_mates(db: Session, item: OrganizeItem, comic: Comic) -> list[Comic]:
    """The other files waiting in the Dump under this file's series name, whatever library they go to."""
    return [other for _, other in _dump_siblings(db, comic, {_key_of(item, comic)})]


def _lead_siblings(db: Session, item: OrganizeItem, comic: Comic) -> list[tuple[OrganizeItem, Comic]]:
    """Siblings a new file may follow: for every library a same-named sibling goes to, the ones in the frame this
    file would be in there (its language and run), so a lead never crosses languages or runs."""
    key = _key_of(item, comic)
    if not key:
        return []
    libraries = {it.library_id for it, _ in _dump_siblings(db, comic, {key}) if it.library_id}
    out: dict[int, tuple[OrganizeItem, Comic]] = {}
    for library_id in sorted(libraries):
        for it, c in frame_siblings(db, item, comic, library_id=library_id):
            if it.library_id == library_id:
                out[c.id] = (it, c)
    return list(out.values())


def keeps_own_format(comic: Comic, fmt: str | None, *, chosen: bool = False) -> bool:
    """A format from another volume (a sibling's edit, the library series' most common format) does not turn a
    file that is evidently a single issue into a collected edition, or the other way round: "X 001 (2001)" (22
    pages) next to X's TPBs stays an issue, so it splits into its run on accept instead of being placed like a
    volume. Between formats of one kind (TPB, omnibus, manga
    volume) the series still decides, and so it does when the file gives no signal of its own. Not for "omnibus",
    unless the user picked it for the title (``chosen``): one thick book made its whole series omnibuses, and then
    every thin volume added to it."""
    if "format" in locked_fields(comic):
        return True  # the user set this comic's format
    if comic.special:
        return True  # a special (an extra from "Attachments") keeps its own format, never a volume's
    if fmt == "one_shot" and comic.format not in (None, "", FMT_UNKNOWN, fmt):
        return True  # one book is one-shot by itself: a special of the title never makes its numbered issues one-shots
    if fmt == FMT_STORY_ARC or comic.format == FMT_STORY_ARC:
        return True  # a story arc is the file name's word (or the user's pick), never a sibling's
    named = name_format(comic.original_name or comic.file_name)
    if named == FMT_ANNUAL and fmt != FMT_ANNUAL:
        return True  # 1.7: "Annual" in the file name: an annual, never the issue (or volume) format of its series
    if named in (FMT_OMNIBUS, FMT_TPB) and fmt and manga_format(fmt, True) != manga_format(named, True) \
            and format_class(fmt) == "collected":
        # 0.70 (an "Omnibus v01" must not be filed as a TPB beside the TPBs): "Omnibus" (or "TPB") in the file
        # name is that file's format; the series' TPBs (or omnibuses) never make it the other one
        return True
    if fmt == FMT_MANGA and not chosen and named == FMT_TPB and (comic.page_count or 0) >= OMNIBUS_MIN_PAGES:
        return True  # a thick "Deluxe" next to the tankobon volumes binds several of them (``_manga_edition``)
    if fmt == FMT_OMNIBUS and not chosen and comic.format in (FMT_TPB, FMT_MANGA) \
            and (0 < (comic.page_count or 0) < OMNIBUS_MIN_PAGES
                 or collection_line(comic.original_name or comic.file_name)):
        return True
    own = evident_class(comic.format, page_count=comic.page_count or 0, number_kind=comic.number_kind or "none",
                        filename_hint=parse_filename(comic.file_name).format_hint)
    return own is not None and format_class(fmt) is not None and format_class(fmt) != own


def _lead_kinds(db: Session, item: OrganizeItem, comic: Comic) -> tuple[str, ...]:
    """The kinds of library whose series may lead this file, by the kind it is recognised for (its proposed library's,
    or the one the user picked). Comics and manga are one family, books and artbooks another; magazines are only led by
    magazines and lead nothing else: a comic and a magazine, or a book, often share a name. Artbooks are recognised by
    the words of a name only: a series of any other kind but a magazine knows better, and they lead a comic too, but no
    numbered issue."""
    library = _library(db, item.library_id)
    kind = library.kind if library is not None else KIND_COMIC
    if kind == KIND_MAGAZINE:
        return (KIND_MAGAZINE,)
    if kind == KIND_BOOK:
        return (KIND_BOOK, KIND_ARTBOOK)
    if kind == KIND_ARTBOOK:
        return (KIND_BOOK, KIND_ARTBOOK, KIND_COMIC, KIND_MANGA)
    return (KIND_COMIC, KIND_MANGA) if comic.number_kind == "issue" else (KIND_COMIC, KIND_MANGA, KIND_ARTBOOK)


def _same_edition(series: Series, item: OrganizeItem, comic: Comic) -> bool:
    """More than the name says the file belongs to this series: its ComicVine volume, or its publisher."""
    if comic.cv_volume_id and series.cv_volume_id == comic.cv_volume_id:
        return True
    name = series.publisher.name if series.publisher is not None else ""
    return bool(name and item.publisher and series_key(name) == series_key(item.publisher))


def series_lead(db: Session, item: OrganizeItem, comic: Comic) -> dict | None:
    """What the other volumes of this series decided (``SHARED`` fields), or None when it is on its own:
    1. a sibling in Dump the user edited (the latest edit wins);
    2. the series already in a library of the file's own kind (``_lead_kinds``): its library, name and most common
       format; its publisher is asked of the run the file joins (``run_publisher``). Not a series of another kind than
       a strong vote names (``kind_evidence.denies``), unless more than its name is the file's (``_same_edition``);
    3. a sibling in Dump that is a manga by its own evidence: the whole series is manga (one volume's ComicInfo or
       ComicVine match is evidence for all of them), but no strong vote may say otherwise. A sibling that only
       followed another one says nothing."""
    from .kind_evidence import denies

    key = _key_of(item, comic)
    if not key:
        return None
    siblings = _lead_siblings(db, item, comic)
    edited = [(it, set(json.loads(it.edited_json or "[]")) & set(SHARED)) for it, _ in siblings]
    edited = [(it, own) for it, own in edited if own]
    if edited:
        # per field: the volume whose user edited that field last (a tie: the one with more own choices); the
        # fields nobody edited follow the same lead
        order = sorted(edited, key=lambda pair: (pair[0].updated_at or utcnow(), len(pair[1])), reverse=True)
        lead = {k: getattr(order[0][0], k) for k in SHARED}
        for k in SHARED:
            for it, own in order:
                if k in own:
                    lead[k] = getattr(it, k)
                    break
        lead["format_chosen"] = any("format" in own for _, own in edited)
        lead["publisher_chosen"] = any("publisher" in own for _, own in edited)
        lead["source"] = "edit" if any("series" in own for _, own in edited) else "sibling"
        return lead
    kinds = _lead_kinds(db, item, comic)
    denied = set() if "library_id" in edited_now(item) else denies(db, comic, kinds)
    rows = db.execute(
        select(Series, Comic.format, func.count(Comic.id).label("n"))
        .join(Comic, Comic.series_id == Series.id).join(Library, Library.id == Series.library_id)
        .where(or_(Series.key == key, Series.key.like(key + "@%")), Library.is_dump.is_(False),
               Library.enabled.is_(True), Library.mode != LIBRARY_IN_PLACE, Library.kind.in_(kinds),
               Comic.missing.is_(False))
        .group_by(Series.id, Comic.format).order_by(func.count(Comic.id).desc(), Series.id)
    ).all()
    row = next((r for r in rows if r[0].library.kind not in denied), None) \
        or next((r for r in rows if _same_edition(r[0], item, comic)), None)
    if row is not None:
        series, fmt, _ = row
        return {"library_id": series.library_id, "format": fmt, "publisher": None, "series": series.name,
                "source": "library"}
    it = None
    if KIND_MANGA in kinds and KIND_MANGA not in denied:
        it = next((it for it, c in siblings if it.library_id and (lib := db.get(Library, it.library_id))
                   and lib.kind == KIND_MANGA and proposed_kind(db, c) == KIND_MANGA), None)
    if it is not None:
        return {"library_id": it.library_id, "format": it.format, "publisher": it.publisher, "series": it.series,
                "source": "manga"}
    return None


def _manga_edition(db: Session, item: OrganizeItem, comic: Comic) -> str | None:
    """The format of a thick file going to a manga library, where its name says more than its length: "Deluxe v01" of
    500 pages is an omnibus (it binds several volumes), "v01-03" of 600 pages is not (``formats.detect_format``; the
    Dump read it before anybody knew it was manga). None: the format it has stays."""
    library = _library(db, item.library_id)
    if library is None or library.kind != KIND_MANGA or "format" in locked_fields(comic) \
            or item.format not in (FMT_TPB, FMT_OMNIBUS) or (comic.page_count or 0) < OMNIBUS_MIN_PAGES:
        return None
    if not comic.number_last and name_format(comic.original_name or comic.file_name) != FMT_TPB:
        return None
    return comic_format(comic, library)


def run_publisher(db: Session, item: OrganizeItem, comic: Comic) -> str | None:
    """The publisher the library knows for this file's edition: that of the series (run) of its name the file joins,
    from the comics in the file's language; its own library first, then the others of that kind. Never one of another
    run, language or kind of library: "Example Hero" of 1984 and of 2019, a book and a comic of one name, or a
    translation usually have different publishers. None when the library has no such series or it has none."""
    library = _library(db, item.library_id)
    key = _key_of(item, comic)
    if library is None or library.is_dump or not key:
        return None
    if library.kind == KIND_BOOK and not (item.number or "").strip():
        return None  # books of one title are not one edition; the volumes of a cycle are
    target = accept_target(db, item, comic)
    others = [lib for lib in regular_libraries(db) if lib.kind == library.kind and lib.id != library.id]
    for lib in (library, *others):
        if target is not None and lib is library:
            series = run_target_series(db, lib.id, key, target, issues=item.format not in VOLUME_FORMATS,
                                       comic=_stand_in(db, item, comic))
        elif target is not None and target[0] != "series":
            series = run_target_series(db, lib.id, key, ("year", target[1]))
        else:
            series = _accept_run(db, _as_library(item, lib.id), comic, key)
        if series is not None and (name := _publisher_in(db, series, comic.language)):
            return name
    return None


def _publisher_in(db: Session, series: Series, language: str | None) -> str | None:
    """The publisher of a series' comics in one language: the series' own when it holds no other language, else the
    most common name of those comics. A file whose language is not known yet follows a series in one language."""
    rows = db.execute(select(func.lower(func.coalesce(Comic.language, "")), Comic.publisher_name, func.count(Comic.id))
                      .where(Comic.series_id == series.id, Comic.missing.is_(False), Comic.trashed.is_(False))
                      .group_by(Comic.language, Comic.publisher_name)
                      .order_by(func.count(Comic.id).desc(), Comic.publisher_name)).all()
    languages = {lang for lang, _name, _n in rows if lang}
    mine = (language or "").lower()
    if (len(languages) > 1 and not mine) or (mine and languages and mine not in languages):
        return None
    names = [series.publisher.name] if len(languages) <= 1 and series.publisher is not None else []
    names += [name for lang, name, _n in rows if not mine or lang == mine]
    return next((n for n in names if n and n.strip() and not is_non_publisher(n)), None)


def _found_manga_publisher(db: Session, item: OrganizeItem, comic: Comic, edited: set[str], libs: list[Library]):
    """The publisher found for this file in the background (``dump_publishers.remembered``) when it publishes manga
    only: it counts like one in the file, so a proposal that goes to Comics because nothing said otherwise goes to
    Manga. Not over a strong vote, a series that leads the file (the caller) or the user's choice. The answer, or
    None."""
    from .dump_publishers import remembered
    from .kind_evidence import decide, manga_publisher

    library = next((lib for lib in libs if lib.id == item.library_id), None)
    manga = next((lib for lib in libs if lib.kind == KIND_MANGA), None)
    if manga is None or library is None or library.kind != KIND_COMIC or item.publisher \
            or edited & {"library_id", "publisher"}:
        return None
    answer = remembered(db, item, comic)
    if answer is None or not manga_publisher(db, answer.publisher) or decide(db, comic).kind is not None:
        return None
    item.library_id = manga.id
    return answer


def _follow_manga(db: Session, item: OrganizeItem, comic: Comic, edited: set[str]) -> None:
    """A volume going to a manga library reads right to left (unless the file says else) and is a tankobon volume,
    like its siblings."""
    lib = db.get(Library, item.library_id) if item.library_id else None
    if lib is None or lib.kind != KIND_MANGA:
        return
    if "format" not in edited:
        item.format = manga_format(item.format, True) or item.format
        if comic.number_kind == "vol" and item.format in ("issue", "unknown"):
            item.format = "manga"  # "v01" names a tankobon volume, whatever its page count says
    read_as_manga(comic)


# 0.45: loads shared by one grouping pass (``dump_group_keys``): every library and the library series of every
# name, each read once (otherwise one cold pass makes thousands of statements, most of them one library each). Only
# loads are cached, never a decision; the pass writes nothing, so they cannot go stale inside it.
_PASS: contextvars.ContextVar[dict | None] = contextvars.ContextVar("organizer_grouping_pass", default=None)


@contextmanager
def grouping_pass(db: Session):
    """Inside it, ``_library`` and ``_library_runs`` answer from two queries made at the start."""
    if _PASS.get() is not None:
        yield
        return
    libraries = {lib.id: lib for lib in db.scalars(select(Library))}
    runs: dict[tuple[int, str], list[Series]] = {}
    shelves = [i for i, lib in libraries.items() if not lib.is_dump]
    for series in db.scalars(select(Series).where(Series.library_id.in_(shelves)).order_by(Series.id)):
        runs.setdefault((series.library_id, (series.key or "").split("@", 1)[0]), []).append(series)
    token = _PASS.set({"db": db, "libraries": libraries, "runs": runs, "shelves": set(shelves)})
    try:
        yield
    finally:
        _PASS.reset(token)


# the groups of the frames an edit changed, while the destinations of all their files are made (``one_grouping``)
_GROUPS: contextvars.ContextVar[dict | None] = contextvars.ContextVar("organizer_one_grouping", default=None)


@contextmanager
def one_grouping(db: Session):
    """Around ``refresh_destination`` for many files of one frame, their values set before it: the group each is
    accepted into (``accept_target``) comes from one grouping of the frame, not from one per file."""
    # the libraries are held here: the session forgets a row nobody holds and reads it again for every file
    token = _GROUPS.set({"db": db, "libraries": list(db.scalars(select(Library))), "groups": {}})
    try:
        yield
    finally:
        _GROUPS.reset(token)


def _accept_group(db: Session, item: OrganizeItem, comic: Comic, key: str) -> str | None:
    """The file's group (``dump_group_keys``) among all files of its series in the Dump, the accepted ones too."""
    def grouped() -> tuple[dict[int, str], dict[int, tuple]]:
        rows = [(item, comic), *_dump_siblings(db, comic, {key}, accepted=True)]
        with db.no_autoflush:
            return dump_group_keys(db, rows), {c.id: (it.library_id, it.format) for it, c in rows}

    shared = _GROUPS.get()
    if shared is None or shared["db"] is not db:
        return grouped()[0].get(comic.id)
    if key not in shared["groups"]:
        shared["groups"][key] = grouped()
    groups, read_as = shared["groups"][key]
    if read_as.get(comic.id) != (item.library_id, item.format):  # its library or format was put right since
        groups = grouped()[0]
    return groups.get(comic.id)


def _pass(db: Session) -> dict | None:
    state = _PASS.get()
    return state if state is not None and state["db"] is db else None


def _library(db: Session, library_id: int | None) -> Library | None:
    if not library_id:
        return None
    state = _pass(db)
    if state is not None and library_id in state["libraries"]:
        return state["libraries"][library_id]
    return db.get(Library, library_id)


def _library_runs(db: Session, library_id: int, key: str) -> list[Series]:
    state = _pass(db)
    if state is not None and library_id in state["shelves"] and key and "@" not in key:
        return list(state["runs"].get((library_id, key), ()))
    # id order, as the pass loads them: the Dump list (inside a pass) and an accept (outside) break ties alike.
    # A range ("A" follows "@"), which the index of (library, key) answers; for a LIKE every series is read
    return list(db.scalars(select(Series).where(
        Series.library_id == library_id, Series.key >= key, Series.key < key + "A",
        or_(Series.key == key, Series.key >= key + "@")).order_by(Series.id)))


def _stand_in(db: Session, item: OrganizeItem, comic: Comic):
    """The Dump comic with the proposal's values, as assign_series would see it on accept (nothing is written to
    the comic)."""
    from types import SimpleNamespace

    library = _library(db, item.library_id)
    fmt = item.format or comic.format
    if library is not None and library.kind == KIND_MANGA:
        fmt = manga_format(fmt, True)
    return SimpleNamespace(
        id=comic.id, format=fmt, number_value=number_value(item.number), cv_volume_id=comic.cv_volume_id,
        series_name=item.series or comic.series_name, library=library, collected_json=comic.collected_json,
        language=comic.language, title=item.title if item.title is not None else comic.title,
        year=item.year, volume=comic.volume, creators_json=comic.creators_json,
        file_name=comic.file_name, original_name=comic.original_name,
        # the accept locks what the user typed (``_finish_applied``); the name of a book's series decides
        locked_fields_json=json.dumps(["series_name"]) if "series" in (item.edited_json or "")
        else comic.locked_fields_json)


def merged_home(db: Session, item: OrganizeItem, comic: Comic, stand_in=None):
    """The series an active merge leads the file to (``merged_names.home`` of the proposal), or None; never over the
    start year the user typed."""
    from .merged_names import home, names

    library, key = _library(db, item.library_id), series_key(item.series or "")
    if library is None or item.run_year or (library.id, key) not in names(db):
        return None
    stand_in = _stand_in(db, item, comic) if stand_in is None else stand_in
    stand_in.special = comic.special
    return home(db, library, stand_in, key)


def _accept_run(db: Session, item: OrganizeItem, comic: Comic, key: str) -> Series | None:
    """The library series (run) the file joins on accept: the same choice assign_series makes
    (library._pick_run); None = it becomes a series of its own (another year's edition, a new run)."""
    from .library import _pick_run

    library = _library(db, item.library_id)
    return _pick_run(db, _stand_in(db, item, comic), library, key) if library is not None else None


def run_target_series(db: Session, library_id: int, key: str, target: tuple[str, int], *,
                      issues: bool = False, comic=None) -> Series | None:
    """The library series an accept target names: the series itself, or the run of this name whose start year
    is that year (None: a new series ``key@year``). ``issues`` (0.46): the frame holds single issues: never
    a run of collected editions the run rule made a series of its own (``library._own_volume_run``; before: a
    user's start year on an issue frame filed the issues into the rule's TPB series and relabelled its lock as
    the user's)."""
    kind, value = target[0], target[1]
    if kind in ("own_year", "owner_own_year"):
        return own_series(db, library_id, key, value, exclude=own_excluded(target), comic=comic)[0]
    if kind == "series":
        series = db.get(Series, value)
        return series if series is not None and series.library_id == library_id else None
    hits = [s for s in _library_runs(db, library_id, key) if s.year == value]
    if issues:
        from .library import _own_volume_run

        hits = [s for s in hits if not _own_volume_run(db, s)]
    return min(hits, key=lambda s: (s.key != f"{key}@{value}", s.id)) if hits else None


def own_excluded(target: tuple | None) -> frozenset[int]:
    """0.45: the library runs an ``own_year`` target was kept apart from (``label_target``)."""
    return target[2] if target is not None and len(target) > 2 else frozenset()


def own_series(db: Session, library_id: int, key: str, year: int, *,
               exclude=frozenset(), comic=None) -> tuple[Series | None, str]:
    """0.44: the series of its own an AI run without evidence goes to: ``key@year`` (then ``key@year-2``, ...),
    the first such key that is free (returned to be created), holds collected editions only (made by an
    earlier file of the run: joined) or, for a single issue, holds the run's issues so far. 1.3: a series of single
    issues of this name that started in that year is the run itself when the edition's own evidence says so
    (``library._reprinted_run`` of ``comic``: its collected ranges, issue numbers, ComicInfo volume year): it joins it. An AI's start year alone is no such evidence. 0.45: never one of
    ``exclude``, the library runs the run rule kept this run apart from (``_volume_dump_runs``: v01-v03
    of 2012-2016 are no part of ``key@2012`` holding v03/v04 of 2018, whatever its key says)."""
    from .library import EARLY_SLACK, holds_issues, issue_fits

    # a single issue joins the run of this name and start year (the series the run's earlier issues made, or the
    # library's own): a series is a title and its start year. Only an issue that series cannot hold (its number is
    # there from other years) gets the next key
    single = comic is not None and comic.format not in VOLUME_FORMATS
    # 1.3: the collected editions of a run join the run's own issues: the series of single issues of this name that
    # started in that year (``EARLY_SLACK``) is the run, unless the run rule kept this run apart from it
    from .library import _reprinted_run

    issues = [s for s in _library_runs(db, library_id, key)
              if s.id not in exclude and s.year and abs(s.year - year) <= EARLY_SLACK and holds_issues(db, s)]
    if issues and comic is not None:
        best = _reprinted_run(db, comic, issues)
        if best is not None:
            return best, best.key
    if single:
        same = next((s for s in issues if s.year == year and issue_fits(db, s, comic)), None)
        if same is not None:
            return same, same.key
    n = 1
    while True:
        candidate = f"{key}@{year}" if n == 1 else f"{key}@{year}-{n}"
        series = db.scalar(select(Series).where(Series.library_id == library_id, Series.key == candidate))
        if series is None:
            return None, candidate
        if series.id in exclude:
            n += 1
            continue
        if not holds_issues(db, series) or (single and issue_fits(db, series, comic)):
            return series, candidate
        n += 1


def existing_series(db: Session, item: OrganizeItem | None, comic: Comic, *,
                    target: tuple[str, int] | None = None) -> dict | None:
    """The library series a Dump file joins on accept ("Amazing Spider-Man Epic Collection", 12 volumes), from the
    proposal's library and series name, the way assign_series picks it (library._pick_run: runs, ComicVine
    volume, volume numbers, another year's edition of an unnumbered book). ``joins`` False: no series of that name, but one linked to the
    same ComicVine volume under another name; the Dump page offers to take its name. ``merged``: why it goes to a series
    of another name (``merged_names``). Database only."""
    if item is None or not item.library_id or not (item.series or "").strip():
        return None
    if (item.format or comic.format) == FMT_BOOK:  # 0.64: a library book's other format: the book's series
        from .dump_books import existing

        if (book_series := existing(db, item, comic)) is not None:
            return book_series
    key = series_key(item.series)
    runs = _library_runs(db, item.library_id, key)
    merged = merged_home(db, item, comic)
    joins = bool(runs) or merged is not None
    if target is not None:  # 0.44: the frame's run (the run rule, the user's start year)
        series = run_target_series(db, item.library_id, key, target,
                                   issues=(item.format or comic.format) not in VOLUME_FORMATS,
                                   comic=_stand_in(db, item, comic))
        joins = series is not None
        if series is None and comic.cv_volume_id:
            series = db.scalar(select(Series).where(Series.library_id == item.library_id,
                                                    Series.cv_volume_id == comic.cv_volume_id).limit(1))
    elif merged is not None:
        series = merged.target
    elif runs:
        series = _accept_run(db, item, comic, key)
    elif comic.cv_volume_id:
        series = db.scalar(select(Series).where(Series.library_id == item.library_id,
                                                Series.cv_volume_id == comic.cv_volume_id).limit(1))
    else:
        series = None
    if series is None:
        return None
    count = db.scalar(select(func.count(Comic.id)).where(
        Comic.series_id == series.id, Comic.missing.is_(False), Comic.trashed.is_(False), Comic.book_id.is_(None)))
    if not count:
        return None
    return {"id": series.id, "name": series.name, "year": series.year, "count": count, "joins": joins,
            **({"merged": merged.reason} if merged is not None and merged.target.id == series.id else {})}


def canonical(db: Session, name: str | None, *, book: bool = False, listed: bool = True) -> str | None:
    from .publishers import canonical as merged_name

    return merged_name(db, name, book=book, listed=listed)


def propose(db: Session, comic: Comic) -> OrganizeItem:
    from .dump_books import library_at_rest

    with library_at_rest(db):
        return _propose(db, comic)


def _propose(db: Session, comic: Comic) -> OrganizeItem:
    item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
    if item is None:
        item = OrganizeItem(comic_id=comic.id)
        db.add(item)
    if item.status == "queued":
        return item  # accepted, its job is about to move it: the proposal the user saw stays as it is
    if item.status in ("applied", "trashed"):  # back in the Dump (a restore from the trash): proposed again
        item.status = "proposed"
        item.message = None
    edited = set(json.loads(item.edited_json or "[]"))
    from .dump_attachments import settle

    settle(db, comic)  # a Dump/Books ZIP an older version read as a broken e-book is an attachment
    forget_manga(db, comic)  # an earlier proposal's reading direction is no evidence for this one

    libs = regular_libraries(db)
    lib_ids = {lib.id for lib in libs}
    if "library_id" in edited and item.library_id not in lib_ids:
        # the library picked on the card was switched off, removed or made in-place since: the pick is no more
        edited -= {"library_id", KEEP_LIBRARY}
        item.edited_json = json.dumps(sorted(edited))
    want_kind = proposed_kind(db, comic)
    target = next((lib for lib in libs if lib.kind == want_kind), None) \
        or next((lib for lib in libs if lib.kind == "comic"), libs[0] if libs else None)
    if item.library_id and "library_id" not in edited:
        from .kind_evidence import decide

        # 1.4: strong votes of different kinds decide nothing: the proposal keeps the library it has and the card
        # offers the kinds to pick (services/kind_evidence.py)
        kept = next((lib for lib in libs if lib.id == item.library_id), None)
        if kept is not None and kept.kind != want_kind and decide(db, comic).conflict:
            target = kept
    from .magazines import is_site_tag

    # a download-site tag inside the file ("example-site.net") is neither a series nor a title
    own_series = (None if is_site_tag(comic.series_name) else comic.series_name) or Path(comic.file_name).stem
    typed = "series_name" in locked_fields(comic)  # the user typed the comic's series name: their spelling
    named = not (target is not None and target.kind not in NAMED_KINDS)
    if not typed and named and bare_line(own_series):
        # 0.56: "Marvel Masterworks" alone (a ComicInfo) is no series; the file name has the character
        from_name = parse_filename(comic.original_name or comic.file_name).series
        if from_name and not bare_line(from_name) and series_key(from_name).startswith(series_key(own_series)):
            own_series = from_name
    line, line_number, line_title = (None, None, None) if typed or not named \
        else split_collection_line(own_series, comic.publisher_name)
    if line and line != comic.series_name:
        own_series = line  # 0.52: "Thor Epic Collection - To Wake the Mangog" (a name scanned before 0.52)
    omnibus_number, omnibus_name = None, False
    if not typed and named:
        # 0.67: "X Omnibus" (a ComicInfo, a sidecar, a name scanned before 0.67) is proposed as "X": the
        # omnibus joins the series of its TPBs, the format says omnibus
        own_series, omnibus_number, omnibus_name = split_omnibus(own_series)
    auto = {
        "library_id": target.id if target else None,
        # a book's publisher cleaned and spelled as the library's ("HELION S.A., ul. ..." -> "Helion")
        # the shared publisher list too, unless the user locked the comic's publisher (publishers.canonical)
        "publisher": canonical(db, comic.publisher_name, book=target is not None and target.kind == KIND_BOOK,
                               listed="publisher_name" not in locked_fields(comic)) or "",
        "series": own_series,
        "number": comic.number or (line_number if line else None) or omnibus_number,
        "year": comic.year,
        "format": comic.format,
        "title": (None if is_site_tag(comic.title) else comic.title) or (line_title if line else None),
    }
    if (omnibus_name or own_format(comic.format, comic.original_name or comic.file_name) == FMT_OMNIBUS) \
            and target is not None and target.kind == KIND_COMIC \
            and comic.format in (None, FMT_UNKNOWN, FMT_TPB) and "format" not in locked_fields(comic):
        # the name said "Omnibus" (0.70: also the file name, when a sidecar or an older scan stored "tpb"); a page
        # count or "TPB" in ComicInfo said less
        auto["format"] = FMT_OMNIBUS
    from .dump_extras import covers_count, propose_extras

    # a file in the series folder's "Attachments" is an extra of the folder's series (a special)
    propose_extras(db, item, comic, auto)
    from .magazines import propose as propose_magazine

    propose_magazine(db, item, comic, auto)  # Dump/Magazines, or a name that looks like an issue
    from .book_titles import propose_cycle
    from .dump_book_folders import propose_folder_cycle

    if target is not None and target.kind == KIND_BOOK:
        propose_cycle(db, comic, auto, edited)  # "Valdor 1. ..." read before its cycle's other volumes
    # a Dump book in a folder of its own: the folder's name as its cycle (none better)
    propose_folder_cycle(db, item, comic, auto, edited)
    from .known_cycles import propose as propose_known_cycle

    propose_known_cycle(db, item, comic, auto, edited)  # else a cycle of the library that its title or name says
    for key, value in auto.items():
        if key not in edited:
            setattr(item, key, value)
    if "format" not in edited:
        item.format = _manga_edition(db, item, comic) or item.format
    covers = covers_count(db, comic)  # alternate covers in the series folder's "Covers": they join it on accept
    if item.covers != covers:
        item.covers = covers
    lead = series_lead(db, item, comic)
    if lead:
        for key in SHARED:
            if key not in edited and lead.get(key) not in (None, ""):
                if key == "library_id" and lead[key] not in lib_ids:
                    continue  # (a sibling not proposed again since its library was switched off)
                if key == "publisher" and item.publisher and not lead.get("publisher_chosen"):
                    continue  # what the file itself says is never replaced by a sibling's
                if key == "format" and keeps_own_format(comic, lead[key], chosen=bool(lead.get("format_chosen"))):
                    continue
                setattr(item, key, lead[key])
    manga_answer = None if lead else _found_manga_publisher(db, item, comic, edited, libs)
    if "series" not in edited and not typed and not (lead and lead.get("source") == "edit"):
        # 0.52: one name per series key, on every proposal pass; never over the user's edit of this file
        # or of its frame (``series_lead`` from an edited sibling)
        from .series_names import dump_name, library_holds, library_spelling

        with db.no_autoflush:
            choice = dump_name(db, item, comic, own_series)
        if choice is not None and series_key(choice.name) == series_key(item.series or ""):
            item.series = choice.name
        if not library_holds(db, item):
            item.series = library_spelling(db, item.library_id, item.series) or item.series
    if "series" not in edited and not typed and not (lead and lead.get("source") == "edit") \
            and (stripped := split_omnibus(item.series))[2] \
            and getattr(_library(db, item.library_id), "kind", KIND_COMIC) in NAMED_KINDS:
        item.series = stripped[0]  # 0.67: a name the lead or the names gave ("X Omnibus") without "Omnibus"
    _follow_manga(db, item, comic, edited)
    _adopt_library_book(db, item, comic, edited)
    from .dump_books import share_format_name

    share_format_name(db, item, comic, edited)  # 0.79: the formats of one Dump book share one name and author
    from . import run_match

    # a series is a run: the matcher's answer for this proposal (database only), from what the file itself says:
    # before the publisher, which is the run's when the file has none
    run_match.refresh(db, item, comic)
    if not item.publisher and "publisher" not in edited:
        item.publisher = run_publisher(db, item, comic) or ""
    # 0.43: a frame whose publisher no file, library series or sibling gives takes the one found for it in the
    # background (services/dump_publishers.py: the ComicVine cache or the AI); the AI's carries a hint
    ai_publisher = web_publisher = False
    if not item.publisher and "publisher" not in edited:
        from .dump_publishers import is_ai, remembered

        answer = manga_answer or remembered(db, item, comic)
        if answer is not None:
            item.publisher = answer.publisher
            ai_publisher = is_ai(answer.source)
            web_publisher = answer.sources_json is not None  # 0.43: found by the AI's web search
    _mark_ai_publisher(item, ai_publisher and "publisher" not in edited, web_publisher)
    _share_publisher(db, item, comic, edited)
    refresh_destination(db, item)
    return item


def _adopt_library_book(db: Session, item: OrganizeItem, comic: Comic, edited: set[str]) -> None:
    """0.64: a Dump book the Books library already has (another format or quality) is proposed as the
    library shows it (services/dump_books.py)."""
    from .dump_books import adopt

    # what only this adoption sets (not in the automatic values above): cleared first, so a file that no longer is
    # the library book (the user typed another title) does not keep the book's author or type
    if "author" not in edited:
        item.author = None
    if not edited & {"book_type", BOOK_TYPE_AI}:
        item.book_type = None
    fit_library_to_book(db, item)
    fit_format_to_library(db, item)
    adopt(db, item, comic, edited)


def _mark_ai_publisher(item: OrganizeItem, ai: bool, web: bool = False) -> None:
    from .dump_publishers import mark

    mark(item, ai, web)


def edited_now(item: OrganizeItem) -> set[str]:
    return set(json.loads(item.edited_json or "[]"))


def _share_publisher(db: Session, item: OrganizeItem, comic: Comic, edited: set[str]) -> None:
    """Volumes of one series in Dump with no lead (a comic series nobody edited, not in a library yet) still go
    to one publisher folder: a volume ComicVine did not match takes the publisher its siblings agree on, and a
    volume that has one gives it to siblings that have none ("Ashen Blade v03" next to v01/v02 of Titan Comics,
    not in "Unknown Publisher"). Never over a publisher the user typed."""
    siblings = frame_siblings(db, item, comic)
    if not siblings:
        return
    if not item.publisher and "publisher" not in edited:
        found = {it.publisher for it, _ in siblings if it.publisher}
        if len(found) == 1:
            item.publisher = found.pop()
    if item.publisher:
        followers = [it for it, _ in siblings if not it.publisher and "publisher" not in edited_now(it)]
        for sibling in followers:
            sibling.publisher = item.publisher
            _mark_ai_publisher(sibling, AI_PUBLISHER in edited_now(item),  # the AI's hint goes with it
                               "publisher_web" in edited_now(item))
        _refresh_destinations(db, followers)


def _refresh_destinations(db: Session, items: list[OrganizeItem]) -> None:
    """``refresh_destination`` for the files of a frame that took a value from one of them."""
    from .dump_books import library_at_rest

    if not items:
        return
    with one_grouping(db), library_at_rest(db):
        for item in items:
            refresh_destination(db, item)


def comic_format(comic: Comic, library: Library) -> str:
    """The format detection gives ``comic`` in a comic-kind ``library`` (Comics, Manga, Artbooks), from what the
    file said when it was read (its name and page count; no file read here): an artbook in Artbooks, else
    formats.detect_format (issue / TPB / omnibus by the page-count rule, a manga volume in Manga)."""
    from .formats import detect_format

    if library.kind in (KIND_ARTBOOK, KIND_BOOK):
        return FMT_BOOK  # 0.28: Books and Artbooks hold books only
    if library.kind == KIND_MAGAZINE:  # an issue ("book" for an e-book file)
        from .magazines import magazine_format

        return magazine_format(comic.file_ext)
    if library.kind == KIND_COMIC and is_story_arc_name(comic.file_name):
        return FMT_STORY_ARC
    return detect_format(page_count=comic.page_count or 0, filename_hint=parse_filename(comic.file_name).format_hint,
                         comicinfo_format=None, number=comic.number, number_kind=comic.number_kind or "none",
                         manga=library.kind == KIND_MANGA, line=collection_line(comic.file_name),
                         pack=bool(comic.number_last))


def format_misfits(fmt: str | None, library: Library | None) -> bool:
    """A format a library of this kind does not hold (0.28): anything but "book" in Books and Artbooks (an
    attachment stays one in Books), "book" in Comics and Manga, a story arc in Manga."""
    if library is None or library.is_dump or not fmt:
        return False
    if library.kind == KIND_BOOK:
        return fmt not in (FMT_BOOK, FMT_ATTACHMENT)
    if library.kind == KIND_ARTBOOK:
        return fmt != FMT_BOOK
    if library.kind == KIND_MAGAZINE:
        return fmt not in (FMT_ISSUE, FMT_BOOK)
    if library.kind == KIND_MANGA and fmt == FMT_STORY_ARC:
        return True
    return fmt == FMT_BOOK


def fit_comic_format(comic: Comic, library: Library | None) -> bool:
    """A comic going to (or edited in) a library gets a format that library holds (``format_misfits``): "book" in
    Books and Artbooks, else the one detection gives (``comic_format``). A format the user chose stays when the
    library holds it; one it does not hold goes (and its lock with it, so the next read of the file may refine
    it). The complement of ``fit_format_to_library`` (0.26). Returns whether the format changed."""
    if not format_misfits(comic.format, library):
        return False
    comic.format = comic_format(comic, library)
    locked = locked_fields(comic)
    if "format" in locked:
        comic.locked_fields_json = json.dumps(sorted(locked - {"format"}))
    settle_collected(comic, library)
    return True


def fit_format_to_library(db: Session, item: OrganizeItem) -> None:
    """A file going to a Books or Artbooks library is a book: its format is "book" at once (an attachment stays
    one), whatever a series lead, a sibling or an earlier edit said (tpb, issue, ...). The
    other way round (0.27): a "book" going to Comics or Manga gets the format detection gives the file, and so
    does a story arc going to Manga (0.28)."""
    from .text_pdf import follow_format

    follow_format(db, item)  # 1.3: the user's comic format first, over a book proposal of the lone-PDF rule
    library = db.get(Library, item.library_id) if item.library_id else None
    if library is not None and library.kind == KIND_MAGAZINE:  # the file type decides
        from .magazines import magazine_format

        comic = db.get(Comic, item.comic_id)
        if comic is not None:
            item.format = magazine_format(comic.file_ext)
        return
    if not format_misfits(item.format, library):
        return
    if library.kind in (KIND_BOOK, KIND_ARTBOOK):
        item.format = FMT_BOOK
        return
    comic = db.get(Comic, item.comic_id)
    if comic is not None:
        item.format = comic_format(comic, library)


def book_unconfirmed(db: Session, item: OrganizeItem, comic: Comic | None = None) -> bool:
    """An evident book the user sent to a library other than Books without confirming it (an edit made before
    0.28, or with the Books library switched on later): an accept refuses it with BOOK_NOT_CONFIRMED."""
    library = db.get(Library, item.library_id) if item.library_id else None
    if library is None or library.is_dump or library.kind in (KIND_BOOK, KIND_MAGAZINE) or books_library(db) is None:
        return False  # an e-book magazine issue is no misfiled book
    edited = set(json.loads(item.edited_json or "[]"))
    if KEEP_LIBRARY in edited or "library_id" not in edited:
        return False  # confirmed, or not the user's choice (fit_library_to_book sends it to Books)
    return item_is_book(db, item, comic)


def fit_library_to_book(db: Session, item: OrganizeItem) -> None:
    """0.28: an evident book's proposal goes to the Books library, whatever a series lead, a sibling or the
    file type said, unless the user chose its library on this file (``library_id`` edited): that choice stays,
    and an accept asks for a confirmation (``KEEP_LIBRARY``) first."""
    library = db.get(Library, item.library_id) if item.library_id else None
    if library is not None and library.kind in (KIND_BOOK, KIND_MAGAZINE):  # a magazine stays one
        return
    edited = set(json.loads(item.edited_json or "[]"))
    if "library_id" in edited or not item_is_book(db, item):
        return
    books = books_library(db)
    if books is not None:
        item.library_id = books.id


UNPACK_PENDING = "Waiting to be unpacked: this ZIP holds comics or books"
SUFFIX_NOTE = "A file with this name already exists - a suffix will be added."
MATCH_HEADS = {  # ``LibraryMatch.message``
    "identical": "An identical file (SHA-256) is already in the library",
    # "file", not "comic": books and magazines get the message too
    "original": "This file is already in the library (same original file)",
    "pages": "This file is already in the library (same pages, metadata differs)",
}


def refresh_destination(db: Session, item: OrganizeItem) -> None:
    """Where the file goes as the proposal is now, and the card's note. A failed accept ("error") keeps its reason
    until the user changes the proposal or accepts again (``_keep_reason``)."""
    from .magazines import settle

    reason = item.message if item.status == "error" else None
    fit_library_to_book(db, item)
    settle(db, item, db.get(Comic, item.comic_id))  # a file going to Magazines is an issue, no collected edition
    fit_format_to_library(db, item)
    comic = db.get(Comic, item.comic_id)
    dest = build_destination(db, item, comic) if comic else None
    item.dest_path = str(dest) if dest else ""
    item.message = None
    if comic and comic.unpack_status == "failed":
        item.message = comic.error
    elif comic and comic.error:
        item.message = f"Broken file: {comic.error}"
    elif comic and comic.unpack_status == "pending":
        item.message = UNPACK_PENDING
    elif dest is None:
        item.message = CHOOSE_LIBRARY
    elif comic and book_unconfirmed(db, item, comic):
        item.message = BOOK_NOT_CONFIRMED
    elif comic:
        match = library_match(db, comic)
        if match is not None:
            item.message = match.message
        elif dest.exists() and not _joins_library_book(db, item, comic):
            item.message = SUFFIX_NOTE
    if reason and item.message in (None, SUFFIX_NOTE):
        _keep_reason(item, reason)


def _keep_reason(item: OrganizeItem, reason: str) -> None:
    """The proposal was made again (another file of its series, the daily pass): why the accept failed stays on the
    card. Not a reason that is asked anew every time and no longer holds: the copy in the library is gone, the ZIP is
    unpacked, the file is back, the book is confirmed, the run is decided, another library is proposed. Such a file is
    an ordinary proposal again."""
    from . import run_match

    asked = (*MATCH_HEADS.values(), BOOK_NOT_CONFIRMED, UNPACK_PENDING, IN_TRASH, GONE, CHOOSE_LIBRARY,
             LIBRARY_OFF)
    if reason.startswith(asked) or (reason == run_match.CHOOSE and not run_match.uncertain(item)):
        item.status = "proposed"
    else:
        item.message = reason


def _joins_library_book(db: Session, item: OrganizeItem, comic: Comic) -> bool:
    from .dump_books import match

    return match(db, item, comic) is not None


class DuplicateFileError(ValueError):
    pass


@dataclass
class LibraryMatch:
    """A library comic a Dump file is a copy of, and why:
    * identical — the same bytes (SHA-256);
    * original — the library comic's file once had these bytes (as it was imported, before ComicInfo.xml was
      written into it, before a conversion, or a version that was replaced); ``origin`` says which;
    * pages — the same page images (content hash), only the metadata files differ."""

    comic: Comic
    kind: str
    origin: str | None = None

    @property
    def message(self) -> str:
        return f"{MATCH_HEADS[self.kind]}: {self.comic.path}"


def ensure_full_hash(comic: Comic) -> str | None:
    """Computes (once) and stores the SHA-256 of the whole file."""
    if not comic.full_hash:
        try:
            comic.full_hash = images.full_hash(Path(comic.path))
        except OSError:
            return None
    return comic.full_hash


def identical_in_library(db: Session, comic: Comic, *, read: bool = True) -> Comic | None:
    """A comic outside the Dump with exactly the same bytes. Cheap fingerprint first;
    a library file is read in full only when its quick hash matches. ``read=False``: the database only (hashes
    computed earlier), for requests."""
    if not comic.quick_hash or (not read and not comic.full_hash):
        return None  # nothing to compare (the list reads stored hashes only)
    # filtered in SQL: files still being copied all share the quick hash of an empty file, and the Dump list asks
    # for every file on every poll (a large Dump with many such rows made every request slow)
    q = (select(Comic).join(Library, Library.id == Comic.library_id)
         .where(Comic.quick_hash == comic.quick_hash, Comic.id != comic.id, Comic.missing.is_(False),
                Library.is_dump.is_(False)).order_by(Comic.id))
    if not read:
        return db.scalars(q.where(Comic.full_hash == comic.full_hash).limit(1)).first()
    for other in db.scalars(q):
        if ensure_full_hash(comic) and ensure_full_hash(other) == comic.full_hash:
            return other
    return None


def library_match(db: Session, comic: Comic, *, read: bool = True, full: bool = False) -> LibraryMatch | None:
    """Whether a Dump file is already in the library: identical bytes, the same original file (the library
    copy changed since), or the same pages.
    ``read=False``: the database only (the Dump list, polled by the page).
    ``read=True``: as the SHA-256 gate always did, a library file is read in full only when its quick hash
    matches; the Dump file's archive directory is read when its content hash is missing (cheap).
    ``full=True`` (the import itself): the Dump file is hashed in full when its SHA-256 is not known yet (the
    Dump analysis job normally did that already)."""
    twin = identical_in_library(db, comic, read=read)
    if twin is not None:
        return LibraryMatch(twin, "identical")
    if read and full:
        ensure_full_hash(comic)
    found = hashes.sha256_history_match(db, comic)
    if found is not None:
        return LibraryMatch(found[0], "original", found[1])
    if read:
        hashes.ensure_content(comic)
    found = hashes.pages_match(db, comic)
    if found is not None:
        return LibraryMatch(found[0], "pages", found[1])
    return None


def library_matches(db: Session, comics: list[Comic]) -> dict[int, LibraryMatch | None]:
    """0.34: ``library_match(read=False)`` for many Dump files at once (the Dump page), in four queries instead of
    four per file (a large group made every poll slow). Same answer as one call per file: the same
    candidates in the same order (by id), the same ``hashes._usable`` check."""
    from .hashes import PAGES, SHA256, _usable

    fulls = sorted({c.full_hash for c in comics if c.full_hash})
    contents = sorted({c.content_hash for c in comics if c.content_hash})
    identical: dict[tuple[str, str], list[Comic]] = {}
    if fulls:
        for other in db.scalars(select(Comic).join(Library, Library.id == Comic.library_id).where(
                Comic.full_hash.in_(fulls), Comic.missing.is_(False), Library.is_dump.is_(False)).order_by(Comic.id)):
            identical.setdefault((other.quick_hash, other.full_hash), []).append(other)
    history: dict[tuple[str, str], list[tuple[int, str]]] = {}
    if fulls or contents:
        for kind, value, comic_id, origin in db.execute(
                select(ComicHash.kind, ComicHash.hash, ComicHash.comic_id, ComicHash.origin).where(or_(
                    (ComicHash.kind == SHA256) & ComicHash.hash.in_(fulls),
                    (ComicHash.kind == PAGES) & ComicHash.hash.in_(contents))).order_by(ComicHash.id)):
            history.setdefault((kind, value), []).append((comic_id, origin))
    same_pages: dict[str, list[Comic]] = {}
    if contents:
        for other in db.scalars(select(Comic).where(Comic.content_hash.in_(contents), Comic.missing.is_(False))
                                .order_by(Comic.id)):
            same_pages.setdefault(other.content_hash, []).append(other)
    wanted = {cid for rows in history.values() for cid, _ in rows}
    if wanted:  # into the identity map: db.get below reads no row twice
        list(db.scalars(select(Comic).where(Comic.id.in_(sorted(wanted)))))

    def from_history(comic: Comic, kind: str, value: str):
        for comic_id, origin in history.get((kind, value), []):
            other = db.get(Comic, comic_id)
            if _usable(comic, other):
                return other, origin
        return None

    out: dict[int, LibraryMatch | None] = {}
    for comic in comics:
        out[comic.id] = None
        if comic.quick_hash and comic.full_hash:
            twin = next((o for o in identical.get((comic.quick_hash, comic.full_hash), []) if o.id != comic.id), None)
            if twin is not None:
                out[comic.id] = LibraryMatch(twin, "identical")
                continue
        if comic.full_hash and (found := from_history(comic, SHA256, comic.full_hash)):
            out[comic.id] = LibraryMatch(found[0], "original", found[1])
            continue
        if comic.content_hash:
            other = next((o for o in same_pages.get(comic.content_hash, []) if _usable(comic, o)), None)
            found = (other, None) if other is not None else from_history(comic, PAGES, comic.content_hash)
            if found:
                out[comic.id] = LibraryMatch(found[0], "pages", found[1])
    return out


def group_key(comic: Comic) -> str:
    """Files that differ only by a number ("Dragon Ball Super v01 (2015)", "v02 (2016)") in one folder share
    this key. Only a fallback for a file without any series key; the Dump page groups by ``dump_group_keys``."""
    stem = Path(comic.file_name).stem.lower()
    return f"{Path(comic.path).parent}|{re.sub(r'\d+', '#', stem)}"


def dump_group_keys(db: Session, rows: list[tuple[OrganizeItem | None, Comic]], *,
                    keys_out: dict[int, str] | None = None, links_out: dict[int, tuple] | None = None,
                    books_out: dict[int, int] | None = None) -> dict[int, str]:
    """The group of every Dump file (comic id -> key), computed from the current proposals on every read: the
    files of one series (``series_key`` of the proposed series, the key edits are shared by) for one target
    library, one language and one run are one frame on the Dump page, whatever their file names or folders say
    ("Saga Epic Collection v02 - A Subtitle (2022) (Digital-SD)" next to "v08 (2026) - Another One (digital)").
    Nothing is stored: a file the analysis job proposes later, or whose series an edit or a ComicVine/AI match
    changes, joins its group on the next list. One file = one language, so a copy in another known language is
    a group of its own; a file whose language is unknown joins the series' language when only one is known.
    Different series stay apart ("X Epic Collection" vs "X Modern Era Epic Collection": other keys). Runs:
    ``_dump_runs``. ``keys_out`` (0.42): receives every file's series key ("" = none), for ``dump_cache``'s
    incremental regroup: a file's group depends only on the files and library series sharing its key.
    The Dump files of ONE book going to Books (its formats, quality versions and attachments) are
    one frame whatever their series keys (``dump_book_frames.merge``: the frame of the book's lead). Such a file's
    group then also depends on the files it meets in ``dump_book_frames.tokens`` buckets: ``links_out``
    receives them per Books file (``dump_cache``'s patch takes those files in), ``books_out`` the book of every Books
    file (the smallest comic id of its files; quality marks per book)."""
    with grouping_pass(db):  # 0.45: libraries and library series read once per pass
        out = _dump_group_keys(db, rows, keys_out)
        _merge_books(db, rows, out, links_out, books_out)
        return out


def _merge_books(db: Session, rows: list[tuple[OrganizeItem | None, Comic]], out: dict[int, str],
                 links_out: dict[int, tuple] | None, books_out: dict[int, int] | None) -> None:
    from .dump_book_frames import merge, rows_of, tokens

    def kind_of(library_id):
        lib = _library(db, library_id)
        return lib.kind if lib is not None and not lib.is_dump else None

    book_rows = rows_of(rows, kind_of)
    if not book_rows:
        return
    books = merge(book_rows, out)
    if links_out is not None:
        links_out.update({r.comic.id: tokens(r) for r in book_rows})
    if books_out is not None:
        books_out.update(books)


def _dump_group_keys(db: Session, rows: list[tuple[OrganizeItem | None, Comic]],
                     keys_out: dict[int, str] | None) -> dict[int, str]:
    base: dict[int, tuple[str, str, str]] = {}
    for item, comic in rows:
        library = str(item.library_id or "") if item else ""
        base[comic.id] = (library, _key_of(item, comic), (comic.language or "").lower())
        if keys_out is not None:
            keys_out[comic.id] = base[comic.id][1]
    known: dict[tuple[str, str], set[str]] = {}
    for library, key, lang in base.values():
        if key and lang:
            known.setdefault((library, key), set()).add(lang)
    buckets: dict[str, list[tuple[OrganizeItem | None, Comic]]] = {}
    out: dict[int, str] = {}
    for item, comic in rows:
        library, key, lang = base[comic.id]
        if not key:
            out[comic.id] = group_key(comic)
            continue
        langs = known.get((library, key), set())
        if not lang and len(langs) == 1:
            lang = next(iter(langs))
        group = f"series|{library}|{key}|{lang}"
        out[comic.id] = group
        buckets.setdefault(group, []).append((item, comic))
    for group, members in buckets.items():
        owned = [(it, c) for it, c in members if _owner_year(it)]
        rest = [(it, c) for it, c in members if not _owner_year(it)]
        for comic_id, run in _dump_runs(db, rest).items():
            if run:
                out[comic_id] = f"{group}|{run}"
        for it, c in owned:  # 0.44: the user's start year decides the run, a boundary no rule crosses
            label = f"o{it.run_year}" if _owns_run(it) else year_label(
                db, it.library_id, base[c.id][1], it.run_year, issues=(it.format or c.format) not in VOLUME_FORMATS)
            out[c.id] = f"{group}|{label}"
    return out


def _owner_year(item) -> int | None:
    return getattr(item, "run_year", None) if item is not None and item.library_id else None


def _owns_run(item) -> bool:
    return RUN_OWN in (getattr(item, "edited_json", None) or "")


def year_label(db: Session, library_id: int, key: str, year: int, *, issues: bool = False) -> str:
    """The run label of a start year: the library run of this name starting that year (``run<id>``), else a new
    run ``y<year>``, the same label the run rule gives, so files of one run make one frame."""
    series = run_target_series(db, library_id, key, ("year", year), issues=issues)
    return f"run{series.id}" if series is not None else f"y{year}"


def ai_only_year(item: OrganizeItem | None, comic: Comic) -> bool:
    """0.64: the proposal's year came from the frame AI only: the file itself (name, ComicInfo) carries none and the
    user did not type it (``YEAR_AI``)."""
    return bool(item is not None and item.year and not comic.year
                and YEAR_AI in (getattr(item, "edited_json", None) or ""))


def own_year(item: OrganizeItem | None, comic: Comic) -> int | None:
    """0.64: the year a Dump file is known by for "is this the same issue": the user's typed year wins, else the
    file's own (name, ComicInfo); never a year only the AI gave."""
    if item is not None and item.year and "year" in edited_now(item) and not ai_only_year(item, comic):
        return item.year
    return comic.year


def ai_years_unsure(members) -> bool:
    """0.64 (a long run without a year in the names, where the frame AI gives years to part of the issues, must not
    become "New series: <name> (<that year>)"): years only the AI gave are no run evidence when they cover
    part of the frame (other files know no year at all) or lie more than AI_YEAR_SPREAD years apart. Such a frame
    is neither split nor given a start year by them; the run check asks the user instead (reason "ai_years").
    The user's start year (``run_year``) and their own year edits are not AI years."""
    ai: list[int] = []
    unknown = False
    for item, comic in members:
        if item is None or item.run_year:
            continue
        if ai_only_year(item, comic):
            ai.append(item.year)
        elif not (item.year or comic.year or comic.cv_volume_id or (comic.volume and comic.volume >= 1930)):
            unknown = True
    return bool(ai) and (unknown or max(ai) - min(ai) > AI_YEAR_SPREAD)


def _dump_runs(db: Session, members: list[tuple[OrganizeItem | None, Comic]]) -> dict[int, str]:
    """The run of each file of one Dump series group ("" = the series as a whole), the way an accept will file
    them, so two runs of one name ("Saga 001 (2001)", "Saga 001 (2019)") are two frames. Only single issues split
    into runs, as on accept (``api.common.run_of``): TPBs, omnibuses and manga volumes of one name stay one group.
    1. a run of this name already in the target library: the one ``library._pick_run`` picks on accept;
    2. else a new run starting in ``library.run_start_year`` (ComicVine's start year, a year as the ComicInfo
       volume); a file that knows only its own year joins the latest of these runs begun by then, like
       ``_pick_run`` (none: one run, as the first accepted file starts it and the others join it);
    3. a file without any year joins the only run of the group, else stays with the series as a whole.
    0.64: in a frame whose AI-only years are no run evidence (``ai_years_unsure``) those years count as none."""
    from .library import _pick_run, run_start_year

    runs: dict[int, str] = {}
    by_year: list[tuple[OrganizeItem, Comic]] = []
    unknown: list[int] = []
    starts: dict[int, int] = {}
    has_runs: dict[tuple[int, str], bool] = {}  # 0.33: one query per library + name, not one per file of the group
    volumes: list[tuple[OrganizeItem, Comic, object]] = []
    unsure = ai_years_unsure(members)  # 0.64: AI-only years that are no run evidence count as no year
    years: dict[int, int] = {}
    for item, comic in members:
        if item is None or not item.library_id:
            continue
        stand_in = _stand_in(db, item, comic)
        if unsure and ai_only_year(item, comic):
            stand_in.year = None
        library = _library(db, item.library_id)
        if library is None or library.kind in (KIND_MANGA, KIND_BOOK):
            continue  # one numbering (a book cycle is one series whatever its years, ``library._pick_run``): no runs
        if (merged := merged_home(db, item, comic, stand_in)) is not None:
            runs[comic.id] = f"run{merged.target.id}"  # a merged series' file: where the merge leads it
            continue
        if comic.special:  # an extra (special) says nothing about the run: it joins the only one
            unknown.append(comic.id)
            continue
        if stand_in.format in VOLUME_FORMATS:
            volumes.append((item, comic, stand_in))
            continue
        from .library import annual_year

        if (annual := annual_year(stand_in, library)) is not None:
            # 1.3: every year of annuals is a run (and a frame) of its own: never quality versions of each other
            series = _pick_run(db, stand_in, library, series_key(item.series or ""))
            runs[comic.id] = f"run{series.id}" if series is not None else f"y{annual}"
            continue
        dated = bool(comic.cv_volume_id or (comic.volume and comic.volume >= 1930))
        if not dated and not stand_in.year:
            unknown.append(comic.id)
            continue
        years[comic.id] = stand_in.year
        key = series_key(item.series or "")
        if (item.library_id, key) not in has_runs:
            has_runs[item.library_id, key] = bool(_library_runs(db, item.library_id, key))
        if has_runs[item.library_id, key]:
            library = _library(db, item.library_id)
            series = _pick_run(db, stand_in, library, key) if library is not None else None
            if series is not None:
                runs[comic.id] = f"run{series.id}"
                continue
        if dated:
            start = run_start_year(db, stand_in)
            if start:
                starts[comic.id] = start
                runs[comic.id] = f"y{start}"
                continue
        by_year.append((item, comic))
    begun = sorted(set(starts.values()))
    from .library import EARLY_SLACK

    for item, comic in sorted(by_year, key=lambda pair: (years[pair[1].id], pair[1].id or 0)):
        # 0.44: the latest run begun by then (a cover date may run EARLY_SLACK years ahead); none: the file starts
        # a run of its own, never a run that began years later ("Star Wardens 008 (2014)" is not of the 2018 run)
        year = years[comic.id]
        earlier = [y for y in begun if y <= year + EARLY_SLACK]
        if not earlier:
            begun = sorted({*begun, year})
            earlier = [year]
        runs[comic.id] = f"y{earlier[-1]}"
    distinct = set(runs.values())
    for comic_id in unknown:
        runs[comic_id] = next(iter(distinct)) if len(distinct) == 1 else ""
    runs.update(_volume_dump_runs(db, volumes))
    return runs


def _volume_dump_runs(db: Session, volumes: list) -> dict[int, str]:
    """0.44: numbered collected editions of one Dump series group split into runs when a volume
    number repeats with another year (``library.volume_runs``), counting the editions already in the target
    library's runs of that name (labels ``run<series id>``); a new run is ``y<year of its first volume>``.
    Unnumbered editions and files without a year stay with the series as a whole (""), as before."""
    if not volumes:
        return {}
    # 0.45: each class of collected editions is numbered apart (``library.volume_class``): TPB v01-v02 and
    # Omnibus v01-v02 are no repeated numbers; same-year labels of two classes still make one frame and series
    # (fan-made ones are a class of their own)
    from .fan_made import fan_made

    classes: dict[tuple[str, bool], list] = {}
    for member in volumes:
        classes.setdefault((member[2].format, fan_made(member[2])), []).append(member)
    out: dict[int, str] = {}
    for members in classes.values():
        out.update(_class_dump_runs(db, members))
    return _one_label_per_year(out)


_OWN = re.compile(r"(o\d{4}(?:-\d+)?)(?:~([\d.]+))?")


def _one_label_per_year(labels: dict[int, str]) -> dict[int, str]:
    """0.46: a new run's editions share its series whatever their class (docs/DEVELOPMENT.md, "Series runs"): TPBs of 2012
    kept apart from library run 5 ("o2012~5") and an omnibus of 2012 the rule kept apart from nothing ("o2012")
    would be two frames and two series (``own_series`` would skip run 5 for one and join it for the other). Same-year
    own-run labels of all classes get one label, kept apart from every run any of them was kept apart from."""
    apart: dict[str, set[int]] = {}
    for label in labels.values():
        m = _OWN.fullmatch(label or "")
        if m:
            apart.setdefault(m.group(1), set()).update(int(x) for x in (m.group(2) or "").split(".") if x)

    def merged(label: str) -> str:
        m = _OWN.fullmatch(label or "")
        if not m:
            return label
        ids = sorted(apart[m.group(1)])
        return m.group(1) + ("~" + ".".join(map(str, ids)) if ids else "")

    return {cid: merged(label) for cid, label in labels.items()}


def _class_dump_runs(db: Session, volumes: list) -> dict[int, str]:
    """``_volume_dump_runs`` for the editions of one class."""
    from .library import _collected_volumes, _fits_run, volume_runs, volume_title

    item0, _comic0, stand_in0 = volumes[0]
    fixed: list[tuple[str, float, int]] = []
    for series in _library_runs(db, item0.library_id, series_key(item0.series or "")):
        fixed += [(f"run{series.id}", n, y, t) for n, y, t in _collected_volumes(db, series, stand_in0)]
    new = [(comic.id, stand_in.number_value, stand_in.year, stand_in.title) for item, comic, stand_in in volumes
           if stand_in.number_value is not None and stand_in.year]
    # a new run of collected editions is a series of its own ("o<year>"): never the series of the single issues
    # of that year, unless evidence says so (the AI split, the user's start year)
    labels = volume_runs(fixed, new)
    # 0.45: nor a library run the rule kept it apart from (a number of both, or out of order), which
    # ``own_series`` could find by its key alone ("key@2012" holding v03/v04 of 2018): "o<year>~<id>.<id>"
    library: dict[int, list] = {}
    for label, n, y, t in fixed:
        library.setdefault(int(label[3:]), []).append((n, y, volume_title(t)))
    out: dict[int, str] = {}
    for label in set(labels.values()):
        if not label.startswith("y"):
            continue
        mine = [(n, y, volume_title(t)) for cid, n, y, t in new if labels.get(cid) == label]
        apart = sorted(sid for sid, vols in library.items() if not _fits_run(mine, vols))
        out[label] = "o" + label[1:] + ("~" + ".".join(map(str, apart)) if apart else "")
    return {cid: out.get(label, label) for cid, label in labels.items()}


def run_label(group: str | None) -> str:
    """The run part of a ``dump_group_keys`` key ("" = the series as a whole)."""
    parts = (group or "").split("|")
    return parts[4] if parts[0] == "series" and len(parts) > 4 else ""


def label_target(label: str) -> tuple[str, int] | None:
    """A run label as an accept target: ("series", id) for ``run<id>``, ("year", start year) for ``y<year>``,
    ("own_year", start year[, runs kept apart]) for ``o<year>[~<id>.<id>]``."""
    m = re.fullmatch(r"run(\d+)", label or "")
    if m:
        return ("series", int(m.group(1)))
    m = re.fullmatch(r"y(\d{4})(?:-\d+)?", label or "")
    if m:
        return ("year", int(m.group(1)))
    m = re.fullmatch(r"o(\d{4})(?:-\d+)?(?:~([\d.]+))?", label or "")
    if not m:
        return None
    # 0.45: a third part, the library runs the rule kept this run apart from (``own_series`` skips them)
    apart = frozenset(int(x) for x in (m.group(2) or "").split(".") if x)
    return ("own_year", int(m.group(1)), apart) if apart else ("own_year", int(m.group(1)))


def accept_target(db: Session, item: OrganizeItem, comic: Comic) -> tuple[str, int] | None:
    """0.44: the run a Dump file's accept must file it into, as its frame on the Dump page says (read before the
    move, while the file is still in the Dump): the user's start year (("owner_year", year): the series gets
    ``year_locked``), or a collected edition the run rule put into a run of its own (``_volume_dump_runs``).
    None = ``library._pick_run`` decides, as before."""
    library = db.get(Library, item.library_id) if item.library_id else None
    if library is not None and item.run_year:
        # the user's start year is decisive; an AI run without evidence: a series of its own
        # 0.45: "owner_own_year" (an AI run the user applied) locks the year as the user's, "own_year" (the run
        # rule's own series, ``label_target``) as the rule's (``Series.year_locked_by``)
        return ("owner_own_year" if _owns_run(item) else "owner_year", item.run_year)
    from . import run_match

    if library is not None and library.kind == KIND_COMIC and (decided := run_match.stored_target(item)) is not None:
        return decided  # the run matcher's decision, or the user's pick among its candidates
    if library is None or library.kind == KIND_MANGA or _stand_in(db, item, comic).format not in VOLUME_FORMATS:
        return None
    key = _key_of(item, comic)
    if not key:
        return None
    return label_target(run_label(_accept_group(db, item, comic, key)))


# what a card says the accept will file: not the notes, nor how the run was found (the folder says which one it is)
FILED = ("library_id", "publisher", "series", "number", "year", "format", "title", "author", "run_year", "book_type",
         "universe", "dest_path")


def shown_stamp(item: OrganizeItem) -> str:
    """The proposal as a card shows it, in short. The page sends it back with the accept, which leaves out a file whose
    proposal is another one now (a background job made it again after the page read the list)."""
    values = json.dumps([getattr(item, name) or None for name in FILED], ensure_ascii=False)
    return hashlib.blake2b(values.encode(), digest_size=8).hexdigest()


def typed_fields(item: OrganizeItem) -> set[str]:
    """The fields of the proposal that hold what the user typed, not a value the AI gave (``AI_VALUE``)."""
    marks = edited_now(item)
    given = {m.removeprefix(AI_VALUE) for m in marks if m.startswith(AI_VALUE)} | ({"year"} if YEAR_AI in marks else set())
    return {k for k in EDITABLE if k in marks} - given


def _title_of(item: OrganizeItem) -> tuple[int | None, str]:
    """What the runs of a proposal are the runs of: its library and its series, whatever the spelling."""
    return item.library_id, series_key(item.series or "") or ""


def restore_marks(item: OrganizeItem, changes: dict, before: list[str]) -> None:
    """An undo of the AI's edit: the marks ("the user typed this") of the fields it put back are again those from
    ``before``; the marks of everything else, what the user typed since included, stay."""
    own = set()
    for key in changes:
        own |= {key, AI_VALUE + key} | {
            "publisher": {AI_PUBLISHER, "publisher_web"}, "year": {YEAR_AI}, "run_year": {RUN_OWN},
            BOOK_TYPE_AI: {"book_type"}}.get(key, set())
    item.edited_json = json.dumps(sorted((edited_now(item) - own) | (set(before) & own)))


def _forget_reason(item: OrganizeItem) -> None:
    """The user changed the proposal: why its accept failed before is history."""
    if item.status == "error":
        item.status = "proposed"


def update_item(db: Session, item: OrganizeItem, changes: dict, *, propagate: bool = True,
                ai: frozenset | set = frozenset()) -> None:
    """The user's change; library, format, publisher and series carry over to the other files of the frame this
    file was in (``frame_siblings``: same target library, series, language and run; not over a field they edited
    themselves) unless ``propagate`` is off (a group the user split, or a frame edit that names its members).
    Number, year and title are the volume's own."""
    frame = frame_siblings(db, item, item.comic) if propagate and any(k in changes for k in SHARED) else []
    was_book = _joins_library_book(db, item, item.comic) if {"title", "author"} & set(changes) else False
    edited = set(json.loads(item.edited_json or "[]"))
    was_title = _title_of(item)
    for key in EDITABLE:
        if key in changes:
            setattr(item, key, changes[key])
            edited.add(key)
            (edited.add if key in ai else edited.discard)(AI_VALUE + key)
    if "run_year" in changes and changes["run_year"] is None:
        edited.discard("run_year")  # emptied: automatic again
        item.run_info_json = None  # 0.66: no run any more, nothing to tell about it
    if RUN_INFO in changes:  # 0.66: written by an AI split (and its undo) only, never typed
        from .run_info import dumps

        item.run_info_json = dumps(changes[RUN_INFO] if isinstance(changes[RUN_INFO], dict) else None)
    if changes.get(RUN_OWN) and item.run_year:
        edited.add(RUN_OWN)  # 0.44: an AI run without evidence of being a library series' run: its own series
    elif "run_year" in changes or RUN_OWN in changes:
        edited.discard(RUN_OWN)  # the user's own start year: the library run of that year, if any
    if "publisher" in changes:
        edited.discard(AI_PUBLISHER)  # 0.43: the user's publisher, no longer the AI's
    if "own_book" in changes:  # 0.66: unticked "joins as a quality version": a book of its own (dump_books.OWN_BOOK)
        (edited.add if changes["own_book"] else edited.discard)("own_book")
    if "year" in changes:  # 0.64: the AI's year (an applied frame answer, ``ai``) or the user's own
        if "year" in ai and changes["year"] is not None:
            edited.add(YEAR_AI)
        else:
            edited.discard(YEAR_AI)
    if "book_type" in changes:  # 0.55: the user's pick (empty = no pick: the AI may classify the book later)
        edited.discard(BOOK_TYPE_AI)
        if not changes["book_type"]:
            item.book_type = None
            edited.discard("book_type")
    elif BOOK_TYPE_AI in changes and "book_type" not in edited:  # the frame AI's: never over the user's pick
        item.book_type = changes[BOOK_TYPE_AI] or None
        if item.book_type:
            edited.add(BOOK_TYPE_AI)
        else:
            edited.discard(BOOK_TYPE_AI)
    if "author" in changes and not changes["author"]:  # 0.56: emptied: the file's own authors again
        item.author = None
        edited.discard("author")
    if "universe" in changes and not changes["universe"]:  # 0.79: emptied: no universe of the user's
        item.universe = None
        edited.discard("universe")
    if "library_id" in changes:  # a confirmation holds for the library it was given for only
        edited.discard(KEEP_LIBRARY)
        if changes.get(KEEP_LIBRARY):
            edited.add(KEEP_LIBRARY)
    elif changes.get("format") == FMT_BOOK:
        library = db.get(Library, item.library_id) if item.library_id else None
        if library is not None and library.kind in (KIND_COMIC, KIND_MANGA):
            edited -= {"library_id", KEEP_LIBRARY}  # "this is a book": it goes to Books (fit_library_to_book)
    if "run_choice" in changes:  # the user's pick among the run matcher's candidates ("" = none)
        from . import run_match

        run_match.set_choice(db, item, changes["run_choice"])
    elif _title_of(item) != was_title:  # the last edit wins over an earlier pick of a run of the other title
        from . import run_match

        run_match.forget_choice(item)
    item.edited_json = json.dumps(sorted(edited))
    item.updated_at = utcnow()
    _follow_manga(db, item, item.comic, edited - {"format"} if "library_id" in changes else edited)
    if item.comic is not None:
        from . import run_match

        run_match.refresh(db, item, item.comic)  # the proposal changed: the matcher is asked again
    _forget_reason(item)
    refresh_destination(db, item)
    if was_book and not _joins_library_book(db, item, item.comic):
        propose(db, item.comic)  # 0.64: a title or author typed apart from the library book: a book of its own
    elif "library_id" in changes and (edited & {"magazine_hint", "magazine_special", "magazine_maybe"}
                                      or getattr(_library(db, item.library_id), "kind", None) == KIND_MAGAZINE):
        propose(db, item.comic)  # "a magazine", "not a magazine": read from the name again (services/magazines.py)
    if {"title", "series", "number"} & set(changes):  # 0.79: the book's other formats take the user's name
        from .dump_books import repropose_format_siblings

        repropose_format_siblings(db, item.comic)
    if item.comic is not None and item.comic.format == FMT_BOOK:  # its attachments go where it goes
        from .dump_attachments import attachments_of

        for att in attachments_of(db, item.comic):
            att_item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == att.id))
            if att_item is not None and att_item.status in ("proposed", "error"):
                refresh_destination(db, att_item)
    shared = {k: getattr(item, k) for k in SHARED if k in changes}
    if not shared or not propagate:
        return
    followers = []
    with db.no_autoflush:  # one write at the end
        for sibling, comic in frame:
            own = set(json.loads(sibling.edited_json or "[]"))
            was_title = _title_of(sibling)
            touched = False
            for key, value in shared.items():
                if key == "format" and keeps_own_format(comic, value, chosen=True):
                    continue
                if key not in own and getattr(sibling, key) != value:
                    setattr(sibling, key, value)
                    touched = True
                    if key == "publisher":
                        _mark_ai_publisher(sibling, False)  # the user's publisher followed: no AI hint
            if touched:
                if _title_of(sibling) != was_title:
                    from . import run_match

                    run_match.forget_choice(sibling)
                    run_match.refresh(db, sibling, comic)
                _follow_manga(db, sibling, comic, own)
                _forget_reason(sibling)
                followers.append(sibling)
        _refresh_destinations(db, followers)  # where each goes depends on what all of them say now
    db.flush()


def follow_match(db: Session, comic: Comic, meta) -> None:
    """The user matched a Dump file on ComicVine (``library.apply_cv`` wrote it): what ComicVine says replaces what was
    typed on the card before, field by field; the rest stays typed (a volume says no number, a one-book volume no
    series). A series or publisher typed for the frame is the match's for all its files; a start year or a run picked
    for the old name goes. ``propose`` comes after."""
    from . import run_match
    from .filename_parser import clean_cv_series

    item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
    if item is None or item.status == "queued":
        return
    series = clean_cv_series(meta.series) or ""
    said = {
        "series": comic.series_name if series and series_key(comic.series_name or "") == series_key(series) else None,
        "publisher": comic.publisher_name if meta.publisher and comic.publisher_name == meta.publisher else None,
        "number": meta.number if comic.number == meta.number else None,
        "title": meta.title if comic.title == meta.title else None,
        "year": meta.year if comic.year == meta.year else None,
    }
    edited = edited_now(item)
    typed = {key: value for key, value in said.items() if value and key in edited}
    changes = {key: value for key, value in typed.items() if key in SHARED}
    if said["series"]:
        if edited & {"run_year", RUN_OWN}:
            changes["run_year"] = None
        if run_match.load(item).get("choice"):
            changes["run_choice"] = ""
    if changes:
        update_item(db, item, changes)
    own = set(typed) - set(SHARED)  # the file's own fields: automatic again, from the match
    edited = edited_now(item) - own - {AI_VALUE + key for key in own} - ({YEAR_AI} if "year" in own else set())
    item.edited_json = json.dumps(sorted(edited))


def _path_taken(path: Path, db: Session | None) -> bool:
    """A path is taken when a file is there, or when the database already points a comic or a trash item at it
    (a missing comic keeps its path; a trash item recorded for a file that was already gone holds its slot)."""
    return path.exists() or db is not None and path_in_database(path, db)


def path_in_database(path: Path, db: Session) -> bool:
    """A comic (a missing one too), a trash item or a variant cover has this path."""
    from ..models import TrashItem, VariantCover

    with db.no_autoflush:
        return (db.scalar(select(Comic.id).where(Comic.path == str(path)).limit(1)) is not None
                or db.scalar(select(TrashItem.id).where(TrashItem.trash_path == str(path)).limit(1)) is not None
                or db.scalar(select(VariantCover.id).where(VariantCover.path == str(path)).limit(1)) is not None)


def _unique_path(dest: Path, db: Session | None = None) -> Path:
    """dest, or "<stem> (n)<ext>" next to it when dest is taken (on disk, or in the database when db is given).
    Double extensions stay whole: "Title (2).fb2.zip", not "Title.fb2 (2).zip"."""
    if not _path_taken(dest, db):
        return dest
    from .books import file_ext

    ext = dest.name[len(dest.name) - len(file_ext(dest.name)):] if file_ext(dest.name) else ""
    stem = dest.name[:len(dest.name) - len(ext)]
    for i in range(2, 1000):
        candidate = dest.with_name(f"{stem} ({i}){ext}")
        if not _path_taken(candidate, db):
            return candidate
    raise OSError("Cannot find a unique file name")


def _move_back(src: Path, dest: Path, before: "safe_move.Stamp | None") -> bool:
    """Undoes a move whose database write failed, so the file is where the database still says it is: only the
    file that was moved (``before``, its stamp taken before the move), never over a file that took ``src``
    meanwhile (safe_move.move_back)."""
    return safe_move.move_back(src, dest, before)


def apply_item(db: Session, item: OrganizeItem, *, allow_duplicate: bool = False,
               with_book: int | None = None, allow_mismatch: bool = False,
               filed: set[int] | frozenset[int] = frozenset()) -> None:
    """Moves an accepted Dump file into its library. ``with_book``: the comic id of its book's lead,
    accepted just before in the same job (``dump_book_frames.accept_order``): a file of that book that is not a
    library book's other format by ISBN or title and author joins it (``dump_books.planned_join``). ``filed``:
    the series the same accept already filed files into (``run_match.before_accept``)."""
    if item.status == "applied":
        return  # a second click or a retry of an already finished item: nothing to do
    comic = db.get(Comic, item.comic_id)
    library = db.get(Library, item.library_id) if item.library_id else None
    if comic is None or library is None or library.is_dump:
        raise ValueError(GONE if comic is None else CHOOSE_LIBRARY)
    from .write_guard import NO_ADD, refuse_in_place

    refuse_in_place(library, NO_ADD)  # an in-place library is never a Dump target
    from . import library_move

    if library_move.library_busy(library.id) or library_move.library_busy(comic.library_id):
        raise RuntimeError(library_move.LOCKED)  # the item goes back to the Dump list with this reason
    if comic.trashed:  # trashed while it waited (the trash keeps it restorable): never pulled out of the trash
        raise ValueError(IN_TRASH)
    if comic.library.is_dump:
        library_disk.require(db, comic.library)  # the Dump's own disk is away: its files are not gone
    if comic.missing:
        raise FileNotFoundError(f"{GONE}: {comic.path}")
    if not comic.library.is_dump:  # the file already left the Dump (an earlier attempt got that far)
        if comic.series_id is None and comic.library_id == library.id:
            _finish_left(db, item, comic, library)
        item.status = "applied"
        return
    if library.kind != KIND_BOOK:  # every book lives in Books (a proposal made before 0.28 goes there now)
        fit_library_to_book(db, item)
        if item.library_id != library.id:
            library = db.get(Library, item.library_id)
            fit_format_to_library(db, item)
            log.info("Accept of %s: a book, filed in %s", comic.file_name, library.name)
    if not library.enabled:  # switched off since the proposal: the file would be on no list there
        raise ValueError(LIBRARY_OFF)
    library_disk.require(db, library)
    if comic.unpack_status in ("pending", "failed"):  # 0.31: a ZIP of comics or books is unpacked, not filed
        from . import unzip

        if not unzip.no_longer_to_unpack(db, comic):
            raise ValueError(UNPACK_PENDING if comic.unpack_status == "pending" else comic.error or UNPACK_PENDING)
        # 0.32: unpacking is off (or it is a book's attachment): filed as the plain file it is. Its row is still
        # the placeholder; the scan of its new place reads it (scanner: ``unzip.no_longer_to_unpack``)
    if book_unconfirmed(db, item, comic):  # the user chose another library for a book and did not confirm it
        raise ValueError(BOOK_NOT_CONFIRMED)
    if not allow_duplicate:
        match = library_match(db, comic, full=True)
        if match is not None:
            raise DuplicateFileError(match.message)
    from . import run_match

    # the run matcher is asked again against the library as it is now: an uncertain answer waits for the user's
    # pick, a run the file cannot belong to for "accept anyway" (``allow_mismatch``)
    run_match.before_accept(db, item, comic, allow_mismatch=allow_mismatch, filed=filed)
    target = accept_target(db, item, comic)  # 0.44: the run its Dump frame shows (read while still in the Dump)
    joins = attach_to = planned = None
    carried: list[int] = []
    if library.kind == KIND_BOOK:  # 0.64: the library book this file becomes another format of (services/dump_books.py)
        from . import dump_attachments
        from .dump_books import joins_on_accept

        joins = joins_on_accept(db, item, comic)
        if joins is None and with_book:  # one Dump frame = one book: the lead accepted before it
            from .dump_books import planned_join

            planned = joins = planned_join(db, item, comic, with_book)
        # a book's Dump attachments follow it; an attachment accepted alone joins the library book its
        # Dump book joins (services/dump_attachments.py). Read while everything is still in the Dump.
        carried = [c.id for c in dump_attachments.attachments_of(db, comic)]
        if comic.format == FMT_ATTACHMENT:
            attach_to = dump_attachments.joins_on_accept(db, item, comic)
    # the file as it enters the library: kept as its original hashes, whatever happens to its bytes later
    ensure_full_hash(comic)
    hashes.ensure_content(comic)
    if planned is not None:  # next to the book's lead, under its name
        from .dump_books import beside

        dest = beside(db, planned, comic)
    else:
        dest = build_destination(db, item, comic)
    assert dest is not None
    from .scanner import is_library_file

    if not is_library_file(library, dest):  # e.g. a CBZ into Books: the next scan of that library would not see it
        raise ValueError(WRONG_LIBRARY_KIND)
    src = Path(comic.path)
    if not src.exists():
        raise FileNotFoundError(f"{GONE}: {src}")
    before = safe_move.stamp(src)
    dest, step = move_written_down(db, comic.id, src, dest, ACCEPTED)
    iostats.record("file_move")
    audit.record("accept", comic.id, src.name, src, dest)
    # Checkpoint right after the move: whatever fails below, the database must know where
    # the file is, or the watcher would register it as a brand-new comic.
    try:
        safe_move.move_sidecar(src, dest)
        note_rename(comic, src.name, dest.name)
        comic.path = str(dest)
        comic.file_name = dest.name
        comic.library_id = library.id
        comic.library = library
        try:
            comic.file_mtime = dest.stat().st_mtime
        except OSError:
            pass
        hashes.remember_current(db, comic, "import")
        db.commit()
    except Exception:
        db.rollback()
        if _move_back(src, dest, before):  # the database still says Dump: the file goes back there
            step.finish()  # (else its journal stays: the next start tries again)
            audit.record("accept undone", comic.id, src.name, dest, src)
        raise
    step.finish()

    try:
        _finish_applied(db, item, comic, library, dest, src, target=target, book=joins, attach_to=attach_to)
    except Exception as exc:
        # The file is in the library and the checkpoint knows it: the item is done, whatever failed after. Rolling
        # it back to "error" would show a Dump card whose file is gone, and a comic without a series is on no
        # list; the series is the minimum, the message says what is missing (the job shows it as a failed item).
        log.exception("Accept of %s: moved, but finishing it failed", dest)
        db.rollback()
        comic, item, library = db.get(Comic, comic.id), db.get(OrganizeItem, item.id), db.get(Library, library.id)
        try:
            comic.series_name = item.series or comic.series_name  # the accepted series: where the user looks for it
            comic.publisher_name = item.publisher or comic.publisher_name
            assign_series(db, comic, library, target=target)
        except Exception:
            log.exception("Accept of %s: no series could be assigned", dest)
        item.status = "applied"
        item.dest_path = str(dest)
        item.message = f"Moved to the library, but finishing it failed: {exc}"[:500]
        db.commit()
        raise AppliedWithError(item.message) from exc
    if library.kind == KIND_BOOK:
        _after_book_accept(db, comic, library, src, carried)


ACCEPTED = "accept"  # the kind of the journals of accepts (audiobooks.Move)


def move_written_down(db: Session, row_id: int | None, src: Path, dest: Path, kind: str):
    """Moves a comic's file (an accept, the trash) to the first free name (never over a file that took it meanwhile, e.g.
    a trash restore; a path a missing or trashed row still holds is skipped too). The move, with the files that follow
    it (sidecar, story arc list), is written down before it is made: an app stopped before the database has it finds the
    file back where it was at the next start (``recover_accepts``, ``trash.recover``), its proposal as the user left it.
    Returns the new path and the move, to ``finish`` after the commit."""
    from .audiobooks import Move, _make_parents
    from .sidecar import sidecar_path
    from .story_arc import companion_for, companion_txt
    from .write_guard import guard_write

    guard_write(src, "move a file")  # before any folder is made
    guard_write(dest, "move a file")
    made = _make_parents(dest.parent)
    for candidate in safe_move.candidates(dest, db):
        plan = [(src, candidate)]
        if sidecar_path(src).exists():
            plan.append((sidecar_path(src), sidecar_path(candidate)))
        if (arc_list := companion_txt(src)) is not None and not companion_for(candidate, arc_list).exists():
            plan.append((arc_list, companion_for(candidate, arc_list)))
        step = Move(candidate, plan, claimed=made, kind=kind)
        step.write_journal(row_id, fsync=kind == ACCEPTED)
        try:
            return safe_move.move_file(src, candidate, db=db, unique=False), step
        except FileExistsError:  # taken in this instant
            step.finish()
        except BaseException:
            step.finish()  # the file is where it was
            raise
    raise OSError(f"Cannot find a free file name for {dest}")


def recover_accepts(db: Session) -> int:
    """At startup: a file whose accept was cut off before the database had its new place goes back to the Dump."""
    from .audiobooks import recover_moves

    return recover_moves(db, kind=ACCEPTED, done=lambda data: db.scalar(
        select(Comic.id).where(Comic.path == data.get("target")).limit(1)) is not None)


def finish_left(db: Session) -> int:
    """At startup: accepts cut off right after the database had the file's new place. Such a comic has no series, so it
    is on no list, and nothing would ever read the card's values again: the accept is finished with them. How many."""
    rows = db.execute(select(OrganizeItem, Comic, Library).join(Comic, Comic.id == OrganizeItem.comic_id)
                      .join(Library, Library.id == Comic.library_id)
                      .where(OrganizeItem.status.in_(("queued", "error")), OrganizeItem.library_id == Library.id,
                             Library.is_dump.is_(False), Comic.series_id.is_(None), Comic.trashed.is_(False))).all()
    done = 0
    for item, comic, library in rows:
        if not Path(comic.path).exists():  # its library is not mounted yet: the next start does it
            continue
        try:
            _finish_left(db, item, comic, library)
            db.commit()
            done += 1
            log.info("The accept of %s, cut off by a stop of the app, is finished", comic.file_name)
        except Exception:  # noqa: BLE001 - one file never stops the start; the next start tries again
            db.rollback()
            log.exception("The accept of %s could not be finished", comic.path)
    return done


def _finish_left(db: Session, item: OrganizeItem, comic: Comic, library: Library) -> None:
    """The steps after the move of an accept that did not get there, as the card says (``apply_item``). What the Dump
    knew before the move (the book accepted before it in the same job) is asked of the library."""
    joins = attach_to = None
    if library.kind == KIND_BOOK:
        from . import dump_attachments
        from .dump_books import joins_on_accept

        joins = joins_on_accept(db, item, comic)
        if comic.format == FMT_ATTACHMENT:
            attach_to = dump_attachments.joins_on_accept(db, item, comic)
    _finish_applied(db, item, comic, library, Path(comic.path), None, target=accept_target(db, item, comic),
                    book=joins, attach_to=attach_to)
    if library.kind == KIND_BOOK:
        dump_attachments.link_waiting(db, comic, library)


def _after_book_accept(db: Session, comic: Comic, library: Library, src: Path, carried: list[int]) -> None:
    """The accepted book's Dump attachments follow it, and one accepted before it is linked now
    (services/dump_attachments.py); so do its ``metadata.opf`` and ``cover.jpg`` once they are all that is left of its
    Dump folder (services/book_opf.py). Each its own commit; never fails the accept."""
    from . import book_opf, dump_attachments

    db.commit()  # the book is filed as it is (what the caller commits next): what follows has its own commits
    try:
        dump_attachments.link_waiting(db, comic, library)
        db.commit()
        if carried:
            dump_attachments.carry(db, comic, carried, library, src)
    except Exception:  # never fails the accept: the attachments stay in the Dump
        db.rollback()
        log.exception("Accept of %s: its attachments could not follow", comic.file_name)
    try:
        if book_opf.follow_accepted(db, comic, src.parent, src.name):
            _remove_empty_parents(db, src.parent)
    except Exception:
        db.rollback()
        log.exception("Accept of %s: the record beside it could not follow", comic.file_name)


class AppliedWithError(RuntimeError):
    """apply_item moved the file (the item is "applied") but could not finish the comic's metadata, series or
    sidecar; the message says what failed. The item must not go back to "error"."""


def _keep_run_info(db: Session, item: OrganizeItem, comic: Comic) -> None:
    """0.66: the AI split's information about the run (when its issues came out) goes to the series the accept
    filed the file into, unless that series already tells something."""
    if not item.run_info_json or comic.series_id is None:
        return
    series = db.get(Series, comic.series_id)
    if series is not None and not series.run_info_json:
        series.run_info_json = item.run_info_json


def _finish_applied(db: Session, item: OrganizeItem, comic: Comic, library: Library, dest: Path, src: Path | None, *,
                    target: tuple[str, int] | None = None, book: Comic | None = None,
                    attach_to: Comic | None = None) -> None:
    # Accepted values become the comic's metadata; edited ones are locked.
    edited = set(json.loads(item.edited_json or "[]"))
    comic.series_name = item.series
    comic.publisher_name = item.publisher or None
    typed = number_range.parse(item.number) if library.kind in (KIND_COMIC, KIND_MANGA) else None
    comic.number = typed[0] if typed else item.number  # the same number keeps the file's range (number_range.py)
    comic.number_value = number_value(comic.number)
    if typed:  # "1-10" typed on the card
        comic.number_last = typed[1]
    comic.year = item.year
    comic.format = manga_format(item.format, library.kind == KIND_MANGA) or item.format
    comic.title = item.title
    field_map = {"series": "series_name", "publisher": "publisher_name", "number": "number",
                 "year": "year", "format": "format", "title": "title"}
    lock(comic, *[field_map[f] for f in edited if f in field_map])
    if "reading_direction" not in locked_fields(comic):
        comic.reading_direction = default_direction(library, comic)
    settle_collected(comic, library)
    from . import run_match

    run_match.name_for_run(db, item, comic, target)  # an edition filed into its run keeps its line name
    assign_series(db, comic, library, target=target)
    run_match.after_accept(db, item, comic)
    _keep_run_info(db, item, comic)
    item.status = "applied"
    item.message = None
    item.dest_path = str(dest)
    db.flush()
    if book is not None:  # 0.64: another format of that library book (before the type and author: they go to it)
        from .dump_books import join

        join(db, comic, book)
    elif attach_to is not None:  # an attachment accepted alone: the library book its Dump book joins
        from .dump_attachments import attach

        attach(db, comic, attach_to)
    elif "own_book" in edited and library.kind == KIND_BOOK:  # 0.66: the user unticked "joins as a version"
        from .book_files import LOCK as BOOK_LOCK

        lock(comic, BOOK_LOCK)  # their "a book of its own": the duplicate detection never links it as a version
    book = _apply_book_type(db, item, comic, library, dest, edited)
    book = _apply_book_author(db, item, comic, library, dest, edited) or book
    if library.kind == KIND_BOOK and item.universe:  # 0.79: the card's universe goes to the book's series
        from . import book_files, book_types
        from .book_universes import apply_dump

        book_files.regroup(db, library, dest.parent)  # a file joining a book as another format: the book's series
        db.flush()
        target_book = book_types.target(db, comic)
        if apply_dump(db, item, target_book, "universe" in edited) and target_book.series_id:
            from .library import tag_series_universe

            for other in tag_series_universe(db, db.get(Series, target_book.series_id)):  # 1.3: its tag at once
                if other is not comic:
                    save_sidecar(db, other)
    if library.kind == KIND_MAGAZINE:  # the other formats of the issue in its folder: one item
        from .magazines import after_accept

        after_accept(db, comic, library, dest)
    save_sidecar(db, comic)
    if book is not None and book is not comic:
        save_sidecar(db, book)
    if src is not None:
        _remove_empty_parents(db, src.parent)
    cleanup_empty_series(db)


def _apply_book_type(db: Session, item: OrganizeItem, comic: Comic, library: Library, dest: Path,
                     edited: set[str]) -> Comic | None:
    """0.55: the book type picked in the Dump, on a file accepted into Books. The file's folder is grouped first
    (``book_files.regroup``, database only, what the next scan does anyway), so a file that joins an existing book
    as another format gives the type to that book. The user's pick ("book_type" edited) is set as the user's
    (locked, ``book_classify`` never asks for it), also over the book's own type: he chose it explicitly for this
    book. The frame AI's proposal fills only an empty, unlocked type. A type no longer on the list is dropped.
    Returns the book's row when a type was set."""
    if library.kind != KIND_BOOK or not item.book_type:
        return None
    from . import book_files, book_types

    chosen = book_types.pick(book_types.type_list(db), item.book_type)
    owner = "book_type" in edited
    if chosen is None or not (owner or BOOK_TYPE_AI in edited):
        return None
    book_files.regroup(db, library, dest.parent)
    book = book_types.target(db, comic)
    if owner:
        book_types.set_by_owner(db, book, chosen)
    elif book_types.apply_ai_type(book, chosen, book_types.type_list(db)) is None:
        return None
    db.flush()
    return book


def _apply_book_author(db: Session, item: OrganizeItem, comic: Comic, library: Library, dest: Path,
                       edited: set[str]) -> Comic | None:
    """0.56: the author(s) typed in the Dump ("author" edited), on a file accepted into Books: the book's (the row
    the file joins as another format, else its own) authors as the user's (locked "creators"), linked at once
    (services/book_authors.py). Returns the book's row.
    Not typed: the proposal's authors (only a library book's, ``dump_books.adopt``, or the other formats' lead's,
    ``dump_books.share_format_name``, fill the field) go to every format of the book as an automatic value, never over
    a lock (so that a PDF does not keep its file name's translator as an author when the card and the proposal
    name another author). Nothing proposed: the file's own authors stay."""
    if library.kind != KIND_BOOK or not item.author:
        return None
    from . import book_authors, book_files, book_types

    names = book_authors.split_names(item.author)
    if not names:
        return None
    book_files.regroup(db, library, dest.parent)
    book = book_types.target(db, comic)
    if "author" in edited:
        book_authors.set_by_owner(db, book, names)
    else:
        book_authors.set_formats_authors(db, book, names)
    db.flush()
    return book


def move_to_library(db: Session, comic: Comic, target: Library) -> Path:
    """Moves a library comic's file (with its sidecar) into another regular library, keeping its
    folder structure and file name, and points the record at the new place. The scanner trusts
    folders, so a comic cannot change library on paper only."""
    from .write_guard import NO_ADD, NO_MOVE, refuse_in_place

    refuse_in_place(comic.library, NO_MOVE)
    refuse_in_place(target, NO_ADD)
    src = Path(comic.path)
    if not src.exists():
        raise FileNotFoundError(f"The file is missing from disk: {src}")
    try:
        rel = src.relative_to(comic.library.path)
    except ValueError:
        rel = Path(src.name)
    from .scanner import is_library_file

    dest = Path(target.path, *rel.parts)
    if not is_library_file(target, dest):  # a CBZ in Books, an EPUB in Comics: that library's scan would not see it
        raise ValueError(WRONG_LIBRARY_KIND)
    before = safe_move.stamp(src)
    dest = safe_move.move_file(src, dest, db=db)  # never over a file that took the name meanwhile
    safe_move.move_sidecar(src, dest)
    iostats.record("file_move")
    try:
        note_rename(comic, src.name, dest.name)
        comic.path, comic.file_name = str(dest), dest.name
        comic.library_id, comic.library = target.id, target
        db.flush()
    except Exception:
        _move_back(src, dest, before)
        raise
    audit.record("move to library", comic.id, src.name, src, dest)
    if "reading_direction" not in locked_fields(comic):
        comic.reading_direction = default_direction(target, comic)
    fit_comic_format(comic, target)  # a book moved to Comics/Manga/Artbooks is a comic now
    settle_collected(comic, target)
    from .folders import prune_empty

    prune_empty(src.parent, src.parents[len(rel.parts) - 1] if len(rel.parts) > 1 else src.parent)
    return dest


def book_group(db: Session, comic: Comic, target: Library) -> list[Comic]:
    """One book's files (one book = up to 3 formats plus attachments, they move together): the comic, the
    files linked to it (``book_id``) and the files of the same name and another type in its folder that
    ``target`` can hold ("Title.epub" + "Title.pdf" + "Title.zip"). The comic first."""
    from .books import file_stem
    from .scanner import is_library_file

    out, seen = [comic], {comic.id}
    folder, stem = Path(comic.path).parent, file_stem(comic.file_name).casefold()
    linked = db.scalars(select(Comic).where(Comic.book_id == comic.id, Comic.missing.is_(False),
                                            Comic.trashed.is_(False)))
    same = db.scalars(select(Comic).where(Comic.library_id == comic.library_id, Comic.missing.is_(False),
                                          Comic.trashed.is_(False), Comic.id != comic.id,
                                          Comic.path.like(str(folder).replace("%", "_") + "/%")))
    for other in [*linked, *same]:
        if other.id in seen or other.library_id != comic.library_id:
            continue
        if other.book_id != comic.id and (Path(other.path).parent != folder
                                          or file_stem(other.file_name).casefold() != stem):
            continue
        if not is_library_file(target, Path(target.path, other.file_name)):
            continue
        seen.add(other.id)
        out.append(other)
    return out


def move_book_to_books(db: Session, comic: Comic, target: Library | None = None) -> list[tuple]:
    """Moves an evident book with its other formats and attachments (``book_group``) into the Books library
    through ``move_to_library`` (one FILE line each, never over a file), makes them books there and links them
    as one book (``book_files.regroup``). Returns the moves ((from, to, stamp), for safe_move.commit_or_move_back).
    Raises ValueError when there is no Books library or a file cannot go there; on any failure the files moved
    before it are moved back."""
    from . import book_files

    target = target or books_library(db)
    if target is None:
        raise ValueError(NO_BOOKS_LIBRARY)
    moves: list[tuple] = []
    group = book_group(db, comic, target)
    try:
        for member in group:
            src, before = Path(member.path), safe_move.stamp(member.path)
            if member.book_id and member.book_id != comic.id:
                member.book_id = None  # it follows this book now; the names link it again in Books
            dest = move_to_library(db, member, target)
            moves.append((src, dest, before))
            if book_files.is_attachment_type(member.file_name):
                book_files.prepare_attachment(member, dest)  # a ZIP or an MP3 that goes with the book
            elif member.format not in (FMT_BOOK, FMT_ATTACHMENT):
                member.format = FMT_BOOK
            member.collected_status = "na"  # its metadata status: library.settle_book_meta (assign_series below)
        for member in group:
            assign_series(db, member, target)
        db.flush()
        for folder in {Path(m.path).parent for m in group}:
            book_files.regroup(db, target, folder)
        cleanup_empty_series(db)
        for member in group:
            save_sidecar(db, member)
    except BaseException:  # the caller gets the moves only on a return: whatever failed, they are undone here
        db.rollback()
        for original, moved_to, before in reversed(moves):
            safe_move.move_back(original, moved_to, before)
        raise
    return moves


NO_BOOKS_LIBRARY = "There is no Books library switched on"


def books_outside_books(db: Session) -> list[Comic]:
    """Diagnostics (0.28): evident books (``evident_book``) filed in Comics or Manga, the main file of each book
    only (a PDF edition next to its EPUB moves with it). Database only."""
    from .archive import COMIC_EXTS
    from .books import BOOK_EXTS, file_stem

    def key(c: Comic) -> tuple[str, str]:
        return str(Path(c.path).parent), file_stem(c.file_name).casefold()

    # 0.32: only the rows that can be evident books are read (the tab opened every comic and ran one query per
    # PDF): format "book" or a type only e-books have; a PDF only next to such a file of the same name
    base = (select(Comic).join(Library, Library.id == Comic.library_id)
            .where(Library.is_dump.is_(False), Library.kind.in_((KIND_COMIC, KIND_MANGA)), Comic.missing.is_(False),
                   Comic.trashed.is_(False)))
    bookish = or_(Comic.format == FMT_BOOK, Comic.file_ext.in_(sorted(BOOK_EXTS - COMIC_EXTS)))
    rows = list(db.scalars(base.where(Comic.book_id.is_(None), bookish).order_by(Comic.path)))
    found = [c for c in rows if evident_book(db, c)]
    partners = {key(c) for c in db.scalars(base.where(bookish, Comic.file_ext != ".pdf"))}
    if partners:
        pdfs = db.scalars(base.where(Comic.book_id.is_(None), Comic.file_ext == ".pdf", Comic.format != FMT_BOOK))
        found += [c for c in pdfs if key(c) in partners and evident_book(db, c)]

    from .book_files import _rank

    by_book: dict[tuple[str, str], Comic] = {}
    for c in found:
        k = key(c)
        if k not in by_book or _rank(c) < _rank(by_book[k]):
            by_book[k] = c
    return sorted(by_book.values(), key=lambda c: c.path)


NAME_HELD = "The entry of a missing file has the original name"


def restore_original_name(db: Session, comic: Comic) -> Path:
    """Undoes a rename made by the app: the file (with its sidecar) gets back the name it arrived
    with, in its current folder. The current extension stays, since a CBR -> CBZ conversion may
    have changed it on purpose. Raises FileExistsError when another file, or the entry of a missing one, holds that
    name. A book file's name is locked then (``book_file_names.LOCK``). Whatever fails after the rename gives the
    file its name back before it is raised: the caller only rolls back."""
    from .write_guard import refuse_in_place

    refuse_in_place(comic.library)
    src = Path(comic.path)
    if not comic.original_name:
        return src
    if comic.missing or not src.exists():
        raise FileNotFoundError(f"The file is missing from disk: {src}")
    from .scanner import library_file_ext

    # the original type is cut off the way the library reads it, so a zipped FB2 in an e-book library keeps
    # one double extension ("Title.fb2.zip", not "Title.fb2.fb2.zip")
    original = Path(comic.original_name).name
    original_ext = library_file_ext(comic.library, original)
    dest = src.with_name(original[:len(original) - len(original_ext)] + comic.file_ext)
    if dest == src:
        _original_name_back(db, comic, src, dest)
        return dest
    if dest.exists() and not safe_move.same_entry(src, dest):
        raise FileExistsError("A different file already uses the original name")
    if path_in_database(dest, db):
        raise FileExistsError(NAME_HELD)
    before = safe_move.stamp(src)
    try:
        safe_move.move_file(src, dest, db=db, unique=False)  # never over a file that took the name meanwhile
    except FileExistsError:
        raise FileExistsError("A different file already uses the original name") from None
    try:
        safe_move.move_sidecar(src, dest)
        _original_name_back(db, comic, src, dest)
    except BaseException:
        if _move_back(src, dest, before):
            audit.record("restore name undone", comic.id, src.name, dest, src)
        raise
    return dest


def _original_name_back(db: Session, comic: Comic, src: Path, dest: Path) -> None:
    """The database's side of ``restore_original_name``: the file is at ``dest`` now."""
    if dest != src:
        iostats.record("file_move")
        audit.record("restore name", comic.id, src.name, src, dest)
        comic.path, comic.file_name = str(dest), dest.name
    comic.original_name = None
    if comic.library is not None and comic.library.kind == KIND_BOOK:
        from .book_file_names import LOCK as FILE_NAME_LOCK

        lock(comic, FILE_NAME_LOCK)  # Tidy up folders never gives this file the book's name again
    db.flush()
    save_sidecar(db, comic)
    if comic.book_id is None and dest != src:  # the sidecars of its other formats name the book's file
        for child in db.scalars(select(Comic).where(Comic.book_id == comic.id, Comic.missing.is_(False),
                                                    Comic.trashed.is_(False))):
            save_sidecar(db, child)


def _remove_empty_parents(db: Session, folder: Path) -> None:
    """Removes folders emptied by a move, never the Dump root or its kind hint folders."""
    from .scanner import DUMP_KIND_FOLDERS

    dump = dump_library(db)
    if dump is None:
        return
    root = Path(dump.path)
    try:
        keep = {root} | {p for p in root.iterdir() if p.is_dir() and p.name.lower() in DUMP_KIND_FOLDERS}
    except OSError:
        keep = {root}
    from .folders import remove_if_empty

    while folder not in keep and root in folder.parents:
        if not remove_if_empty(folder):  # one listing, junk only, rmdir (a file copied in meanwhile stays)
            return
        folder = folder.parent


def pending_dump_comics(db: Session) -> list[Comic]:
    dump = dump_library(db)
    if dump is None:
        return []
    return list(db.scalars(select(Comic).where(Comic.library_id == dump.id, Comic.missing.is_(False))))


def dump_analysis_order(db: Session, comic_ids: list[int] | None = None) -> list[int]:
    """0.33: the Dump files the ``dump_analyze`` job goes through, in one query and as ids only (the job loads each
    comic when it gets to it): the files without a proposal first, the ones the Dump page shows as "analysing",
    then the proposals it refreshes, each part by id. ``comic_ids``: only those. Otherwise new files wait
    behind the refresh of many proposals that change nothing."""
    dump = dump_library(db)
    if dump is None:
        return []
    proposed = select(OrganizeItem.id).where(OrganizeItem.comic_id == Comic.id).exists()
    ids = list(db.scalars(select(Comic.id).where(Comic.library_id == dump.id, Comic.missing.is_(False))
                          .order_by(proposed, Comic.id)))
    if comic_ids:
        wanted = set(comic_ids)
        ids = [i for i in ids if i in wanted]
    return ids

