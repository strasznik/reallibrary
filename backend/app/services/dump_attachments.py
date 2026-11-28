"""An attachment-type file (ZIP, RAR, 7Z, ...: ``books.ATTACHMENT_EXTS``) waiting in Dump/Books next to a
Dump book of the same name is that book's attachment, as in the Books library (services/book_files.py).

* Read: the scanner reads such a file in Dump/Books as an attachment (never opened, a placeholder cover), as it
  does in Books; older builds read it as an e-book and failed ("Not an e-book format: .zip"). A row read
  that way is settled on its next proposal (``settle``, from ``organizer.propose``; ``misread`` lists them for the
  startup, ``main._dump_book_attachments``).
* Which book (``book_for``; the lead of that book's files, ``dump_book_frames.attachment_lead``, also
  when several names of ONE book fit, or only the cleaned names do): the Dump books (format "book") of its folder, by
  ``book_files.attachment_key``: the
  same name ignoring case, else the longest book name its own starts with followed by a separator ("X - kody.zip"),
  else the one book name that is its own followed by a separator and more ("X.zip" next to "X-ebookpoint.pdf": the
  shop's suffix). Several books that fit equally: none (no guessing, the file stays as it is). Only attachment-type
  files are ever pulled in: an EPUB, MOBI or PDF of another title never is.
* The card (``card``): "Attachment of the book <file>", and the library book it will join when that book does.
* Accepting the book (``organizer.apply_item`` -> ``carry``, after the book's accept is committed): its attachments
  follow into its folder, each its own move and commit (``safe_move.move_file``, never over a file, " (n)" on a
  taken name; moved back when the database write fails; FILE line "accept"), named after the book's new file the
  way the library names attachments (``attachment_name``: "<book stem><what followed the book's name>.<ext>", so
  "X.zip" of "X-ebookpoint.pdf" becomes "<book stem>.zip"), and linked to the book as an attachment
  (``book_files.link``: locked, in the sidecar); to the library book when the accepted file joined one as another
  format (``dump_books.join``). One that cannot follow (an identical file in the library, the user sent it to
  another library, a failed move) stays in the Dump with its card; the book's accept stands.
* Accepting the attachment alone (``destination``, ``joins_on_accept``): it goes where its book will go, named the
  same way, linked at once when that book joins a library book; otherwise the Books names link it when the book
  follows (``book_files.regroup`` of the folder on the book's accept, same name = one book).
* Duplicates never see it: attachments have no content hash and the duplicate scans leave format "attachment" out.
"""

import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import (
    FMT_ATTACHMENT,
    FMT_BOOK,
    KIND_BOOK,
    ROLE_ATTACHMENT,
    Comic,
    Library,
    OrganizeItem,
)

log = logging.getLogger(__name__)

WAITING = ("proposed", "error", "new", "queued")


def in_books_area(library: Library | None, path: str | Path) -> bool:
    """Dump/Books (or a folder below it): where the Dump reads every file as a book or a book's attachment."""
    from .scanner import content_kind

    return library is not None and library.is_dump and content_kind(library, Path(path)) == KIND_BOOK


def is_attachment_file(library: Library | None, path: str | Path, db: Session | None = None) -> bool:
    """An attachment-type file in Dump/Books: read as an attachment, never as an e-book. With ``db``,
    also a document with a marker tail that names a book (``book_files.marker_attachment``); without it, a document
    with a marker tail (the caller knows it was read as an attachment)."""
    from .book_files import has_marker, is_attachment_type, marker_attachment

    if not in_books_area(library, path):
        return False
    name = Path(path).name
    if is_attachment_type(name):
        return True
    return marker_attachment(db, library, path) if db is not None else has_marker(name)


def _loose_attachment(comic: Comic | None) -> bool:
    return comic is not None and comic.format == FMT_ATTACHMENT and comic.book_id is None and not comic.missing \
        and not comic.trashed and comic.unpack_status not in ("pending", "failed") \
        and is_attachment_file(comic.library, comic.path)


def _folder_rows(db: Session, comic: Comic) -> list[Comic]:
    folder = Path(comic.path).parent
    rows = db.scalars(select(Comic).where(Comic.library_id == comic.library_id, Comic.missing.is_(False),
                                          Comic.trashed.is_(False), Comic.book_id.is_(None),
                                          Comic.path.like(str(folder).replace("%", "_") + "/%")))
    return [c for c in rows if Path(c.path).parent == folder]


def _books_in(rows: list[Comic]) -> list[Comic]:
    from .book_files import is_attachment_type

    return [c for c in rows if c.format == FMT_BOOK and c.file_role != ROLE_ATTACHMENT
            and not is_attachment_type(c.file_name)]


def book_for(db: Session, comic: Comic, rows: list[Comic] | None = None) -> Comic | None:
    """The Dump book this Dump attachment goes with, or None. The lead of that book's files
    (``dump_book_frames.attachment_lead``: several names that are ONE book, e.g. a PDF and its quality version "(1)",
    or a cleaned name, count; different books never)."""
    from .dump_book_frames import attachment_lead

    if not _loose_attachment(comic):
        return None
    books = [b for b in _books_in(rows if rows is not None else _folder_rows(db, comic)) if b.id != comic.id]
    return attachment_lead(db, comic, books)


def _main_of(db: Session, c: Comic) -> Comic:
    return db.get(Comic, c.book_id) if c.book_id else c


def library_book_for_name(db: Session, name: str, library_id: int | None = None) -> Comic | None:
    """The ONE book of a Books library an attachment named ``name`` goes with (``book_files``'
    name rules on the name without its marker, against the library book files' names and original names); None when
    no book or several books fit (no guessing). ``library_id``: only that library."""
    from .book_files import _key, match_keys, own_key

    own = own_key(name)
    first = own.replace("–", "-").split("-")[0].split("_")[0].split(" ")[0].split(".")[0]
    if len(own) < 3 or len(first) < 3:
        return None
    libs = select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False), Library.enabled.is_(True))
    if library_id is not None:
        libs = libs.where(Library.id == library_id)
    like = first.replace("%", "_").replace("\\", "_") + "%"
    rows = [c for c in db.scalars(select(Comic).where(
        Comic.library_id.in_(libs), Comic.format == FMT_BOOK, Comic.missing.is_(False), Comic.trashed.is_(False),
        (Comic.file_name.like(like)) | (Comic.original_name.like(like))).limit(500))
        if c.file_role != ROLE_ATTACHMENT]
    if not rows:
        return None
    keys: dict[str, set[int]] = {}
    for c in rows:
        for n in (c.file_name, c.original_name):
            if n:
                keys.setdefault(_key(n), set()).add(_main_of(db, c).id)
    found = match_keys(own, list(keys))
    mains = {m for k in found for m in keys[k]}
    return db.get(Comic, mains.pop()) if len(mains) == 1 else None


def library_book_for(db: Session, comic: Comic, item: OrganizeItem | None = None) -> Comic | None:
    """A loose Dump/Books attachment with no Dump book of its own (``book_for``): the library book its name names
    (``library_book_for_name``), in the library its proposal goes to."""
    if not _loose_attachment(comic) or book_for(db, comic) is not None:
        return None
    if item is None:
        item = _item_of(db, comic)
    return library_book_for_name(db, comic.file_name, item.library_id if item is not None else None)


def attachments_of(db: Session, book: Comic) -> list[Comic]:
    """The Dump attachments that go with this Dump book (read before its accept moves it)."""
    from .book_files import _key

    if book.format != FMT_BOOK or book.book_id is not None or not in_books_area(book.library, book.path):
        return []
    folder = str(Path(book.path).parent).replace("%", "_") + "/%"
    if db.scalar(select(Comic.id).where(Comic.library_id == book.library_id, Comic.format == FMT_ATTACHMENT,
                                        Comic.book_id.is_(None), Comic.missing.is_(False), Comic.trashed.is_(False),
                                        Comic.path.like(folder)).limit(1)) is None:
        return []  # the usual case (no attachment anywhere below the folder): one cheap query, no rows loaded
    rows = _folder_rows(db, book)
    out = []
    for c in rows:
        if c.id != book.id and _loose_attachment(c):
            found = book_for(db, c, rows)
            # the book's lead, or a file of its very name (another format of one stem, as in 0.92)
            if found is not None and (found.id == book.id or _key(found.file_name) == _key(book.file_name)):
                out.append(c)
    return out


def attachment_name(name: str, book_name: str, base: str) -> str:
    """The attachment ``name`` of the book file ``book_name`` once the book's file is named ``base`` (a stem): what
    followed the book's name stays ("X - kody.zip" -> "<base> - kody.zip"); the same name, or a name the book's only
    started with ("X.zip" of "X-ebookpoint.pdf"), becomes the book's ("<base>.zip")."""
    from .book_file_names import _prefix_rest, real_ext, stem_of
    from .book_files import has_marker, marker_split
    from .organizer import safe_file_name

    rest = _prefix_rest(stem_of(name), stem_of(book_name))
    if has_marker(name):
        # the name without its marker is not the book's very name ("X-dodatek.zip" of "X-ebookpoint.epub",
        # "X-Ebookpoint.pl-notatki.txt"): "<base>-<marker>" ("X - kody.zip" of "X.epub" keeps " - kody")
        head, tail = marker_split(name)
        if _prefix_rest(head, stem_of(book_name)) != "":
            rest = "-" + tail
    return safe_file_name(base + (rest or ""), real_ext(name))


def _item_of(db: Session, comic: Comic) -> OrganizeItem | None:
    return db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))


def _book_and_item(db: Session, item: OrganizeItem | None, comic: Comic) -> tuple[Comic, OrganizeItem] | None:
    """This attachment's Dump book and that book's proposal, when the book goes to the same library."""
    book = book_for(db, comic)
    if book is None:
        return None
    book_item = _item_of(db, book)
    if book_item is None or book_item.status not in WAITING:
        return None
    if item is not None and item.library_id and book_item.library_id != item.library_id:
        return None
    return book, book_item


def destination(db: Session, item: OrganizeItem, comic: Comic) -> Path | None:
    """Where this Dump attachment goes on its own accept: next to the place its book goes, under the book's name."""
    from .book_file_names import stem_of
    from .organizer import build_destination

    found = _book_and_item(db, item, comic)
    if found is None:
        # no Dump book: the library book its name names, into that book's folder under its name
        lib_book = library_book_for(db, comic, item)
        if lib_book is None or lib_book.library_id != item.library_id:
            return None
        return Path(lib_book.path).parent / attachment_name(comic.file_name, lib_book.file_name,
                                                             stem_of(lib_book.file_name))
    book, book_item = found
    dest = build_destination(db, book_item, book)
    if dest is None:
        return None
    return dest.parent / attachment_name(comic.file_name, book.file_name, stem_of(dest.name))


def joins_on_accept(db: Session, item: OrganizeItem, comic: Comic) -> Comic | None:
    """Read before the move: the library book this attachment is linked to on its own accept (the library book its
    Dump book joins as another format), or None."""
    from .dump_books import joins_on_accept as book_joins

    found = _book_and_item(db, item, comic)
    if found is None:  # the library book its name names
        lib_book = library_book_for(db, comic, item)
        return lib_book if lib_book is not None and lib_book.library_id == item.library_id else None
    return book_joins(db, found[1], found[0]) if found is not None else None


def card(db: Session, item: OrganizeItem | None, comic: Comic) -> dict | None:
    """What the Dump card shows: "Attachment of the book <file>" (and the library book it will be linked to)."""
    if comic.format != FMT_ATTACHMENT:
        return None
    book = book_for(db, comic)
    if book is None:
        lib_book = library_book_for(db, comic, item)  # "Attachment of the library book ..."
        if lib_book is None:
            return None
        title = lib_book.title or lib_book.series_name or lib_book.file_name
        return {"comic_id": None, "file_name": lib_book.file_name, "title": title, "in_library": True,
                "library_book": {"id": lib_book.id, "title": title}}
    book_item = _item_of(db, book)
    joins = None
    if book_item is not None and book_item.status in WAITING:
        from .dump_books import joins_on_accept as book_joins

        joins = book_joins(db, book_item, book)
    return {"comic_id": book.id, "file_name": book.file_name,
            "title": (book_item.title if book_item is not None else None) or book.title or book.file_name,
            "library_book": {"id": joins.id, "title": joins.title or joins.series_name or joins.file_name}
            if joins is not None else None}


def attach(db: Session, comic: Comic, book: Comic) -> bool:
    """After an accept's move: ``comic`` (an attachment, in the library now) becomes ``book``'s attachment. False
    (logged) when it cannot."""
    from . import book_files

    if book.missing or book.trashed:
        log.info("Accept of %s: the book %s is gone, kept as a loose attachment", comic.file_name, book.id)
        return False
    try:
        book_files.link(db, comic, book, ROLE_ATTACHMENT)
    except ValueError as exc:
        log.info("Accept of %s: not linked to book %s: %s", comic.file_name, book.id, exc)
        return False
    return True


def carry(db: Session, book: Comic, attachment_ids: list[int], library: Library, book_src: Path) -> int:
    """After the book's accept (committed): its Dump attachments (``attachments_of``, read before the move) follow it
    (see the module's text). Never fails the accept. Returns how many moved."""
    from . import book_files
    from .organizer import _remove_empty_parents

    target = book_files.book_of(db, book) or book  # joined a library book as another format: that book's
    moved = 0
    for att_id in attachment_ids:
        try:
            if _carry_one(db, db.get(Comic, att_id), book, target, library, book_src):
                moved += 1
        except Exception:
            db.rollback()
            log.exception("Accept of %s: attachment %s not moved along", book.file_name, att_id)
    if moved:
        try:
            _remove_empty_parents(db, book_src.parent)
        except OSError:
            pass
        log.info("Accept of %s: %d attachment(s) moved along", book.file_name, moved)
    return moved


def _carry_one(db: Session, att: Comic | None, book: Comic, target: Comic, library: Library, book_src: Path) -> bool:
    from .. import audit, iostats
    from . import book_files, hashes, safe_move
    from .book_file_names import stem_of
    from .library import note_rename
    from .organizer import _move_back, ensure_full_hash, library_match

    if att is None:
        return False
    db.refresh(att)
    if not _loose_attachment(att) or Path(att.path).parent != book_src.parent:
        return False
    item = _item_of(db, att)
    if item is not None and (item.status not in WAITING or (item.library_id and item.library_id != library.id)):
        return False  # accepted or trashed meanwhile, or the user sent it to another library
    if library_match(db, att, full=True) is not None:
        log.info("Accept of %s: attachment %s is in the library already, left in the Dump", book.file_name,
                 att.file_name)
        return False
    src = Path(att.path)
    if not src.exists():
        return False
    ensure_full_hash(att)
    dest = Path(book.path).parent / attachment_name(att.file_name, book_src.name, stem_of(book.file_name))
    before = safe_move.stamp(src)
    dest = safe_move.move_file(src, dest, db=db)  # never over a file: " (n)" on a taken name
    iostats.record("file_move")
    audit.record("accept", att.id, src.name, src, dest)
    try:
        safe_move.move_sidecar(src, dest)
        note_rename(att, src.name, dest.name)
        att.path, att.file_name = str(dest), dest.name
        att.library_id, att.library = library.id, library
        try:
            att.file_mtime = dest.stat().st_mtime
        except OSError:
            pass
        book_files.prepare_attachment(att, dest)
        hashes.remember_current(db, att, "import")
        if item is not None:
            item.status, item.message, item.dest_path = "applied", None, str(dest)
        db.flush()
        book_files.link(db, att, target, ROLE_ATTACHMENT)
        db.commit()
    except Exception:
        db.rollback()
        if _move_back(src, dest, before):  # the database still says Dump: the file goes back there
            audit.record("accept undone", att.id, src.name, dest, src)
        raise
    return True


def link_waiting(db: Session, book: Comic, library: Library) -> None:
    """After a book's accept into Books: an attachment accepted before it (alone, so loose in the folder the book
    went to) is linked by the names now (``book_files.regroup``, database only: what the next scan does)."""
    from . import book_files

    if library.kind != KIND_BOOK or book.book_id is not None:
        return
    folder = Path(book.path).parent
    if any(book_files.is_attachment_type(c.file_name) for c in book_files._folder_members(db, library, folder)
           if c.id != book.id and c.book_id is None):
        book_files.regroup(db, library, folder)


# --- rows read as broken e-books by older builds ------------------------------------------------------------------

def settle(db: Session, comic: Comic) -> bool:
    """A Dump/Books attachment-type file read as an e-book by an older version ("Not an e-book format: .zip", listed
    as unreadable): read as an attachment now (database, and a placeholder cover; the file is not opened). True when
    it changed."""
    from . import book_files, images, pages, unreadable
    from .books import file_ext, file_stem, placeholder_cover

    if comic.format == FMT_ATTACHMENT or comic.missing or comic.trashed or comic.book_id is not None \
            or not is_attachment_file(comic.library, comic.path, db):
        return False
    if comic.unpack_status in ("pending", "failed"):
        # a ZIP marked to unpack that is a book's attachment now (a marker word in its name, a book of its
        # name in the Dump or the library): an attachment, the unpack note goes
        from .unzip import no_longer_to_unpack

        if not no_longer_to_unpack(db, comic):
            return False
        comic.unpack_status = comic.unpack_note = None
    path = Path(comic.path)
    from . import hashes

    hashes.clear_content(comic)  # a document read as a book had pages to compare: an attachment has none
    book_files.prepare_attachment(comic, path)
    comic.error = None
    unreadable.clear(comic)
    try:
        cover = placeholder_cover(file_stem(path.name), file_ext(path.name).lstrip(".").upper())
        pages.store_cover(comic, cover)
        comic.cover_hash = images.dhash(cover)
        comic.cover_width, comic.cover_height = 480, 720
    except OSError as exc:  # the thumbnails disk: the cover comes with the next scan
        log.warning("Dump attachment %s: no placeholder cover now: %s", path, exc)
    return True


def misread(db: Session) -> list[int]:
    """Ids of the Dump rows ``settle`` would change (the startup proposes them again). One query."""
    from .book_files import MARKER_DOC_EXTS
    from .books import ATTACHMENT_EXTS
    from .unzip import no_longer_to_unpack

    dumps = select(Library.id).where(Library.is_dump.is_(True))
    rows = db.scalars(select(Comic).where(Comic.library_id.in_(dumps), Comic.missing.is_(False),
                                          Comic.trashed.is_(False), Comic.book_id.is_(None),
                                          Comic.format != FMT_ATTACHMENT,
                                          Comic.file_ext.in_(sorted(ATTACHMENT_EXTS | MARKER_DOC_EXTS))))
    # also documents with a marker word read as books, and ZIPs marked to unpack that are attachments now
    return [c.id for c in rows if is_attachment_file(c.library, c.path, db)
            and (c.unpack_status not in ("pending", "failed") or no_longer_to_unpack(db, c))]
