"""One book, several files (Books library): other formats of the same book and its attachments.

A book is its own row (``Comic.book_id`` NULL). Its other formats (``file_role`` "format") and attachments
(``file_role`` "attachment", optional ``attachment_label``) point at that row and have no series, so lists,
series pages, OPDS feeds and duplicate checks see one book. Reading progress stays per file.

Who decides:
* the file names: files in one folder with the same name and another type ("Title.epub", "Title.pdf",
  "Title.zip") are one book, linked as soon as they are scanned (database only, nothing on disk changes);
* the user: a file linked or unlinked by hand is locked (locked field "book"), names no longer move it;
* anything else is a suggestion (``suggested_book_id``) the user accepts or dismisses: a file whose name
  starts with a book's name ("Title - maps.pdf"), an attachment-only file (ZIP, MP3, ...) whose name one book's
  name starts with ("Title.zip" next to "Title-ebookpoint.pdf", ``attachment_key``), or an
  attachment-only file in a folder with a single book. The Dump uses the same rule (services/dump_attachments.py).

The link is also written to the file's sidecar ("book": the book's file name), so a rescan after a database
loss brings links made by hand back.
"""

import logging
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, aliased

from ..models import FMT_ATTACHMENT, KIND_BOOK, ROLE_ATTACHMENT, ROLE_FORMAT, Comic, Library
from .books import ATTACHMENT_EXTS, BOOK_ARCHIVE_EXTS, BOOK_EXTS, file_ext, file_stem
from .library import assign_series, cleanup_empty_series, lock, locked_fields, save_sidecar

log = logging.getLogger(__name__)

LOCK = "book"  # locked field: the user linked or unlinked this file by hand
ROLES = (ROLE_FORMAT, ROLE_ATTACHMENT)
# Which format is the book in the lists (and opens on "Read") when the names make a group: the ones the
# browser reads first. A main file the user picked ("make main") is never changed.
PREFERRED = (".epub", ".kepub", ".pdf", ".cbz", ".cbr", ".cb7", ".cbt", ".azw3", ".mobi", ".azw", ".fb2", ".fb2.zip", ".prc", ".pdb", ".djvu", ".djv",
             ".docx", ".odt", ".html", ".htm", ".rtf", ".txt")


def _rank(comic: Comic) -> int:
    return PREFERRED.index(comic.file_ext) if comic.file_ext in PREFERRED else len(PREFERRED)


# What may follow a book's name in the name of a file that goes with it ("Title - maps", "Title (audio)",
# "Title_extras", "Title.maps"); spaces before them are allowed. A bare space is not one of them: "Foundation and
# Empire" is another book, not an attachment of "Foundation".
_SEPARATORS = ("-", "–", "(", "[", "_", ".")


# ("...-dodatek.zip" is an extra, no need to unpack it; "...-notatki.txt" are notes to the book): a marker word after a separator in the name makes a file a book's attachment: an archive is never
# unpacked, a document (otherwise a book format) is never a book of its own. Folded (case, diacritics); the name
# without the marker is what matches the book (``own_key``)
MARKERS = frozenset({
    "dodatek", "dodatki", "extras", "extra", "materialy", "kody", "przyklady", "examples", "code", "bonus",
    "attachment", "attachments", "zalacznik", "zalaczniki",
    "notatki", "notes", "errata", "przypisy", "footnotes", "cheatsheet", "sciaga", "summary", "streszczenie",
})
MARKER_EXTS = frozenset({".zip", ".rar", ".7z"})  # archives: attachment-type already; the marker stops the unpack
# documents that are otherwise book formats: with a marker they are attachments
MARKER_DOC_EXTS = frozenset({".txt", ".pdf", ".doc", ".docx", ".odt", ".rtf", ".md", ".html", ".htm"})


def _fold_word(word: str) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKD", word.replace("ł", "l").replace("Ł", "L"))
    return "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()


# a second word that may follow the marker at the name's end ("kody źródłowe", "materiały dodatkowe")
MARKER_QUALIFIERS = frozenset({"zrodlowe", "zrodlowy", "dodatkowe", "dodatkowy", "do", "ksiazki", "source", "files"})
_MARKER_SEPS = "-–_.([{"


def marker_split(name: str | Path) -> tuple[str, str] | None:
    """(the stem before the marker, the marker tail as written) when the name ENDS with a marker word (optionally
    + one qualifier: "kody źródłowe") that follows a separator ("X-dodatek.zip" -> ("X", "dodatek"), "X - kody
    źródłowe.zip", "X (extras).zip", "X_kody.zip"); None otherwise: a marker in the middle ("Notes from Underground"),
    the first word, or after a bare space ("Clean Code.pdf") is part of a title."""
    import re

    stem = file_stem(Path(str(name)).name)
    words = list(re.finditer(r"[^\W_]+", stem))
    if len(words) < 2:
        return None
    last = _fold_word(words[-1].group(0))
    if last in MARKERS:
        at = len(words) - 1
    elif last in MARKER_QUALIFIERS and len(words) >= 3 and _fold_word(words[-2].group(0)) in MARKERS:
        at = len(words) - 2
    else:
        return None
    if at == 0:
        return None
    m = words[at]
    before = stem[:m.start()].rstrip(" ")
    if not before or before[-1] not in _MARKER_SEPS:  # "Clean Code": a bare space is no separator
        return None
    head = before.rstrip(" " + _MARKER_SEPS)
    return (head, stem[m.start():].rstrip(" )]}")) if head else None


def has_marker(name: str | Path) -> bool:
    """A marker tail on an archive or a document (``marker_split``). An archive with it is an attachment, never
    unpacked; a document only when its name without the marker names a book (``marker_attachment``)."""
    return file_ext(name) in (MARKER_EXTS | MARKER_DOC_EXTS) and marker_split(name) is not None


def is_attachment_type(name: str | Path) -> bool:
    """ZIP, MP3, JPG, ...: a file that only ever goes with a book (by its type alone; a document with a marker tail
    is one only when it names a book: ``marker_attachment``, decided when it is read)."""
    return file_ext(name) in ATTACHMENT_EXTS


def marker_attachment(db: Session, library: Library | None, path: str | Path) -> bool:
    """("...-notatki.txt" = notes to the book): a document (``MARKER_DOC_EXTS``) whose name ends
    with a marker word is a book's attachment when its name without the marker names a book (``match_key``): a book
    file next to it, or (in the Dump) exactly one book of a Books library. Without such a book it stays a book
    ("Robert C. Martin - Clean-Code.pdf")."""
    import os

    path = Path(path)
    if library is None or file_ext(path.name) not in MARKER_DOC_EXTS or marker_split(path.name) is None:
        return False
    own = own_key(path.name)
    names = []
    try:
        with os.scandir(path.parent) as it:
            for entry in it:
                if entry.name != path.name and entry.is_file() and file_ext(entry.name) in BOOK_EXTS \
                        and marker_split(entry.name) is None:
                    names.append(_key(entry.name))
    except OSError:
        return False
    if match_key(own, names) is not None:
        return True
    if not library.is_dump:
        return False
    from .dump_attachments import library_book_for_name

    return library_book_for_name(db, path.name) is not None


def own_key(name: str | Path) -> str:
    """The key an attachment's name matches books with: ``_key`` of the name without its marker ("X-dodatek.zip" ->
    "x"), else of the whole name."""
    split = marker_split(name) if has_marker(name) else None
    return split[0].casefold().strip() if split else _key(str(name))


def loose_role(comic: Comic) -> str:
    """The role of a file that belongs to no book."""
    return ROLE_ATTACHMENT if is_attachment_type(comic.file_name) else ""


def _key(name: str) -> str:
    return file_stem(name).casefold().strip()


def _alive(comic: Comic | None) -> bool:
    return comic is not None and not comic.missing and not comic.trashed


def applies(library: Library | None) -> bool:
    """Books, and Magazines: one issue in several formats is one item, linked the same way."""
    return library is not None and library.kind in (KIND_BOOK, "magazine") and not library.is_dump


def book_of(db: Session, comic: Comic) -> Comic | None:
    return db.get(Comic, comic.book_id) if comic.book_id else None


def children(db: Session, book: Comic) -> list[Comic]:
    """Other formats first, then attachments; by file name."""
    rows = db.scalars(select(Comic).where(Comic.book_id == book.id, Comic.missing.is_(False),
                                          Comic.trashed.is_(False)))
    return sorted(rows, key=lambda c: (c.file_role != ROLE_FORMAT, c.file_name.casefold()))


def suggestions(db: Session, book: Comic) -> list[Comic]:
    rows = db.scalars(select(Comic).where(Comic.suggested_book_id == book.id, Comic.book_id.is_(None),
                                          Comic.missing.is_(False), Comic.trashed.is_(False)))
    return sorted(rows, key=lambda c: c.file_name.casefold())


def _folder_members(db: Session, library: Library, folder: Path) -> list[Comic]:
    prefix = str(folder).rstrip("/") + "/"
    rows = db.scalars(select(Comic).where(Comic.library_id == library.id, Comic.missing.is_(False),
                                          Comic.trashed.is_(False), Comic.path.startswith(prefix, autoescape=True)))
    return [c for c in rows if Path(c.path).parent == folder]


# --- linking ---------------------------------------------------------------------------------------------------

def _set_link(db: Session, comic: Comic, book: Comic, role: str, label: str | None = None) -> bool:
    """Points ``comic`` (and anything that pointed at it) at ``book``. True when something changed."""
    changed = False
    for child in db.scalars(select(Comic).where(Comic.book_id == comic.id)):
        child.book_id = book.id
        changed = True
    if (comic.book_id, comic.file_role) != (book.id, role):
        comic.book_id, comic.file_role = book.id, role
        changed = True
    if label is not None and comic.attachment_label != (label or None):
        comic.attachment_label = label or None
        changed = True
    if comic.suggested_book_id is not None or comic.book_ref is not None:
        if comic.book_ref is not None and comic.book_ref != book.file_name:  # it waited for another book
            comic.version_default = False
            comic.attachment_label = label or None
        comic.suggested_book_id = comic.book_ref = None
        changed = True
    if comic.series_id is not None:
        comic.series_id = None  # a format or an attachment is not a book of the series
        changed = True
    _carry_type(comic, book)
    if comic.meta_status in ("ai_wait", "pending", "error"):
        comic.meta_status = "skipped"  # 0.29: never asked on its own; it shares the book's AI result
        changed = True
    return changed


def _carry_type(comic: Comic, book: Comic) -> bool:
    """0.55: a book that becomes another format of a book (a better format took its place, a hand link) gives its
    type, and the user's lock on it, to a book that has none: the type is the book's, not lost with the row."""
    from .book_types import LOCK as TYPE_LOCK

    if not comic.book_type or book.book_type:
        return False
    book.book_type = comic.book_type
    if TYPE_LOCK in locked_fields(comic):
        lock(book, TYPE_LOCK)
    return True


def _set_loose(db: Session, comic: Comic, *, waits_for: Comic | None = None) -> None:
    """The file is a book (or a loose attachment) of its own. ``waits_for``: until that book is back from the trash:
    ``regroup`` links them again then (``book_ref``), and the file is what it was in it (attachment, label, default)."""
    comic.book_id = None
    comic.book_ref = waits_for.file_name[:512] if waits_for is not None else None
    if comic.book_ref is None:
        comic.version_default = False  # 0.59: the default version of a book it no longer belongs to
        comic.attachment_label = None
    if comic.book_ref is None or comic.file_role != ROLE_ATTACHMENT:
        comic.file_role = loose_role(comic)
    if comic.library is not None:
        assign_series(db, comic, comic.library)  # back in the lists as a book (or a loose attachment) of its own


def link(db: Session, comic: Comic, book: Comic, role: str, label: str | None = None, *, sidecar: bool = True) -> None:
    """By hand: ``comic`` becomes a format or an attachment of ``book``. ``sidecar`` False: the caller writes them,
    after its commit."""
    if role not in ROLES:
        raise ValueError("The role is a format or an attachment")
    if book.id == comic.id:
        raise ValueError("A file cannot belong to itself")
    if book.book_id:  # picked a format or an attachment: the book is the one it belongs to
        book = db.get(Comic, book.book_id) or book
        if book.id == comic.id:
            raise ValueError("A file cannot belong to itself")
    if not _alive(book) or book.file_role == ROLE_ATTACHMENT:
        raise ValueError("Pick a book, not an attachment")
    if role == ROLE_FORMAT and is_attachment_type(comic.file_name):
        raise ValueError("This file type can only be an attachment")
    if book.library_id != comic.library_id:
        raise ValueError("The book is in another library")
    if role == ROLE_FORMAT and comic.book_id != book.id:  # 0.59: up to 3 formats, up to 3 quality versions of each
        from .book_versions import check_room, files_of

        check_room([c for c in files_of(db, book) if c.id != comic.id], comic.file_ext)
    if comic.book_id != book.id:
        comic.version_default = False  # that was the choice for the book it belonged to
    _set_link(db, comic, book, role, label)
    lock(comic, LOCK)
    db.flush()
    cleanup_empty_series(db)
    for c in (book, *children(db, book)) if sidecar else ():  # 0.55: the book too (it may have taken the file's type)
        save_sidecar(db, c)


def unlink(db: Session, comic: Comic, *, sidecar: bool = True) -> None:
    """By hand: the file stands on its own again (a book, or a loose attachment)."""
    if not comic.book_id:
        return
    _set_loose(db, comic)
    lock(comic, LOCK)
    db.flush()
    if sidecar:
        save_sidecar(db, comic)


def set_label(db: Session, comic: Comic, label: str | None) -> None:
    label = (label or "").strip()[:120] or None
    if comic.attachment_label != label:
        comic.attachment_label = label
        db.flush()
        save_sidecar(db, comic)


def make_main(db: Session, comic: Comic) -> Comic:
    """Another format becomes the book's own row (shown in the lists, carries the series); the old one becomes
    one of its formats. Returns the previous book."""
    old = book_of(db, comic)
    if old is None or comic.file_role != ROLE_FORMAT:
        raise ValueError("Only another format of a book can become its main file")
    series_id = old.series_id
    comic.book_id, comic.file_role, comic.attachment_label = None, "", None
    for child in db.scalars(select(Comic).where(Comic.book_id == old.id, Comic.id != comic.id)):
        child.book_id = comic.id
    for waiting in db.scalars(select(Comic).where(Comic.suggested_book_id == old.id)):
        waiting.suggested_book_id = comic.id  # suggestions follow the book, not the file it used to be
    old.book_id, old.file_role, old.series_id = comic.id, ROLE_FORMAT, None
    comic.series_id = series_id
    _carry_type(old, comic)  # 0.55: the book keeps its type
    lock(comic, LOCK)
    lock(old, LOCK)
    db.flush()
    for c in (comic, *children(db, comic)):
        save_sidecar(db, c)
    return old


def accept_suggestion(db: Session, comic: Comic) -> None:
    book = db.get(Comic, comic.suggested_book_id) if comic.suggested_book_id else None
    if not _alive(book):
        raise ValueError("The suggested book is gone")
    link(db, comic, book, ROLE_ATTACHMENT)


def dismiss_suggestion(db: Session, comic: Comic) -> None:
    comic.suggested_book_id = None
    lock(comic, LOCK)  # the names would suggest it again
    db.flush()
    save_sidecar(db, comic)


def release(db: Session, book: Comic) -> None:
    """``book`` is going away (trash, missing on disk): its first other format takes its place; with no other
    format left the attachments stand on their own (nothing is hidden behind a book that is gone)."""
    rest = children(db, book)
    if not rest:
        return
    formats = [c for c in rest if c.file_role == ROLE_FORMAT]
    if formats:
        heir = formats[0]
        heir.book_id, heir.file_role = None, ""
        for c in rest:
            if c is not heir:
                c.book_id = heir.id
        if heir.library is not None:
            assign_series(db, heir, heir.library)
    else:
        for c in rest:
            _set_loose(db, c)
    db.flush()
    for c in rest:
        save_sidecar(db, c)


def repair(db: Session, library: Library) -> int:
    """Formats and attachments whose book is missing or in the trash: see ``release``. Database only."""
    if not applies(library):
        return 0
    owner = aliased(Comic)
    gone = db.scalars(select(Comic.book_id).outerjoin(owner, owner.id == Comic.book_id).where(
        Comic.library_id == library.id, Comic.book_id.is_not(None), Comic.missing.is_(False), Comic.trashed.is_(False),
        or_(owner.id.is_(None), owner.missing.is_(True), owner.trashed.is_(True))
    ).distinct().order_by(Comic.book_id)).all()
    fixed = 0
    for book_id in gone:
        book = db.get(Comic, book_id)
        if book is not None:
            release(db, book)
        else:  # the row is gone for good
            for c in db.scalars(select(Comic).where(Comic.book_id == book_id)):
                _set_loose(db, c)
        fixed += 1
    if fixed:
        db.flush()
    return fixed


# --- the names decide ------------------------------------------------------------------------------------------

def _prefixed(name: str, base: str) -> bool:
    """"title - maps" starts with "title" followed by a separator (spaces before it allowed); a space alone
    does not count."""
    if len(name) <= len(base) or not name.startswith(base):
        return False
    rest = name[len(base):].lstrip(" ")
    return bool(rest) and rest[0] in _SEPARATORS


MIN_SHORT_NAME = 3  # "X.zip" goes with "X-ebookpoint.pdf" only when "X" is at least this long


def attachment_key(name: str, book_keys) -> str | None:
    """The book an attachment-type file (e.g. a ZIP of the same name) goes with, by name.
    ``name``: the attachment's file name; ``book_keys``: the folder's books as ``_key`` (stem, folded). Returns the
    matching key, or None:

    * the same name (case ignored);
    * else a book whose name the attachment's starts with, followed by a separator ("Title - maps", "Title_extras",
      ``_prefixed``): the longest such book (the most specific: "Title - Part 2 - maps" goes with "Title - Part 2");
    * else a book whose name is the attachment's followed by a separator and more ("X.zip" next to
      "X-ebookpoint.pdf", a shop's suffix): only when exactly one book name is such, else None (no guessing).
    """
    return match_key(own_key(name), book_keys)


def match_key(own: str, book_keys) -> str | None:
    """``attachment_key`` for a name already in ``_key`` form."""
    found = match_keys(own, book_keys)
    return found[0] if len(found) == 1 else None


def match_keys(own: str, book_keys) -> list[str]:
    """Every book name ``match_key`` weighs: [the same name], [the longest it starts with], or every name that is its
    own + separator + more (sorted; ``match_key`` takes one only when it is the only one). The callers
    still take several when they are files of ONE book ("X-ebookpoint.pdf" and its version "X-ebookpoint (1).pdf":
    ``dump_book_frames.attachment_targets``, ``regroup``)."""
    keys = {k for k in book_keys if k}
    if not own:
        return []
    if own in keys:
        return [own]
    shorter = [k for k in keys if _prefixed(own, k)]
    if shorter:
        return [max(shorter, key=len)]
    if len(own) < MIN_SHORT_NAME:
        return []
    return sorted(k for k in keys if _prefixed(k, own))


def _may_be_attachment(comic: Comic) -> bool:
    """An EPUB, MOBI, FB2, ... is always a book (0.51: so is a CBZ/CBR/CB7/CBT: a format of a book of the same
    name, never suggested as an attachment); a PDF or an attachment-type file can go with one."""
    return comic.format == FMT_ATTACHMENT or comic.file_ext not in (BOOK_EXTS - {".pdf"}) | BOOK_ARCHIVE_EXTS


def regroup(db: Session, library: Library, folder: Path) -> list[Comic]:
    """Links and suggestions for one folder from the file names (database only). Files locked by the user
    are left alone. Returns the rows that changed (their sidecars are written here)."""
    if not applies(library):
        return []
    members = _folder_members(db, library, folder)
    if not members:
        return []
    changed: dict[int, Comic] = {}
    by_name = {c.file_name: c for c in members}
    by_id = {c.id for c in members}

    # 0. a file restored from the trash may still point at a book that is gone meanwhile, or still in the trash
    for c in members:
        if c.book_id and not _alive(book := db.get(Comic, c.book_id)):
            _set_loose(db, c, waits_for=book if book is not None and book.trashed else None)
            changed[c.id] = c

    # 1. links restored from sidecars ("book": the book's file name), waiting for the book to be scanned
    for c in members:
        if c.book_ref and not c.book_id:
            book = by_name.get(c.book_ref)
            if book is not None and book is not c and not book.book_id:
                role = ROLE_ATTACHMENT if c.file_role == ROLE_ATTACHMENT or is_attachment_type(c.file_name) \
                    else ROLE_FORMAT
                if _set_link(db, c, book, role) and book.book_type:
                    changed[book.id] = book  # 0.55: it may have taken the file's type (``_carry_type``)
                changed[c.id] = c

    # 2. same name, another type: one book
    groups: dict[str, list[Comic]] = {}
    for c in members:
        groups.setdefault(_key(c.file_name), []).append(c)
    for files in groups.values():
        if len(files) < 2:
            continue
        ids = {c.id for c in files}
        holding = set(db.scalars(select(Comic.book_id).where(Comic.book_id.in_(ids))))
        # the group's books: loose ones and formats of a book in this group; not a file the user took out
        books = [c for c in files if not is_attachment_type(c.file_name) and c.file_role != ROLE_ATTACHMENT
                 and (c.book_id is None or c.book_id in ids)
                 and not (c.book_id is None and LOCK in locked_fields(c) and c.id not in holding)]
        if not books:
            continue
        picked = [c for c in books if c.book_id is None and c.id in holding and LOCK in locked_fields(c)]
        main = picked[0] if picked else min(books, key=lambda c: (_rank(c), c.id not in holding, c.id))
        if main.book_id is not None:  # a better format than the current book arrived: it takes the book's place
            main.book_id, main.file_role = None, ""
            changed[main.id] = main
        type_before = main.book_type
        for c in files:
            if c is main or c.book_id == main.id:
                continue
            if LOCK in locked_fields(c) and not (c.book_id in ids or c.id in holding):
                continue  # linked elsewhere or taken out by the user
            role = ROLE_ATTACHMENT if is_attachment_type(c.file_name) or c.file_role == ROLE_ATTACHMENT \
                else ROLE_FORMAT
            if _set_link(db, c, main, role):
                changed[c.id] = c
        if main.book_type != type_before:
            changed[main.id] = main  # its sidecar keeps the type it took over
        if main.id in changed and main.series_id is None:
            assign_series(db, main, library)

    # 3. suggestions: "Title - maps.pdf" next to "Title.epub"; a ZIP/MP3 next to the only book in the folder
    books_here = [c for c in members if not c.book_id and not is_attachment_type(c.file_name)
                  and c.file_role != ROLE_ATTACHMENT]
    with_children = set(db.scalars(select(Comic.book_id).where(Comic.book_id.in_([b.id for b in books_here]))))
    wanted: dict[int, int | None] = {}
    for c in members:  # by name first: "Title - maps.pdf" is the book's, not a second book in the folder
        if not c.book_id and LOCK not in locked_fields(c) and c.id not in with_children and _may_be_attachment(c):
            name = _key(c.file_name)
            prefixed = [b for b in books_here if b is not c and _prefixed(name, _key(b.file_name))]
            if prefixed:
                wanted[c.id] = max(prefixed, key=lambda b: len(b.file_name)).id
            elif is_attachment_type(c.file_name) or c.format == FMT_ATTACHMENT:
                name = own_key(c.file_name)  # "X-dodatek.zip" matches as "X"
                # "X.zip" next to "X-ebookpoint.pdf": a suggestion (a name the book's only starts with
                # is weaker evidence than the same name, which step 2 links); one such book only. Several names that
                # are files of ONE book (its formats and quality versions: the same main) are that one book
                others = [b for b in members if b is not c and not is_attachment_type(b.file_name)
                          and b.file_role != ROLE_ATTACHMENT and (b.book_id is None or b.book_id in by_id)]
                keys = match_keys(name, [_key(b.file_name) for b in others])
                found = [b for b in others if _key(b.file_name) in keys] if keys != [name] else []
                mains = {b.book_id or b.id for b in found}
                if len(mains) == 1:
                    wanted[c.id] = mains.pop()
                elif len(keys) == 1 and (loose := [b for b in found if b.book_id is None]):
                    wanted[c.id] = min(loose, key=lambda b: (_rank(b), b.id)).id
    real_books = [b for b in books_here if b.id not in wanted]
    for c in members:
        want = wanted.get(c.id)
        if want is None and not c.book_id and LOCK not in locked_fields(c) and c.id not in with_children \
                and is_attachment_type(c.file_name) and len(real_books) == 1:
            want = real_books[0].id
        if c.suggested_book_id != want:
            c.suggested_book_id = want
            changed[c.id] = c

    if changed:
        db.flush()
        cleanup_empty_series(db)
        for c in changed.values():
            save_sidecar(db, c)
    return list(changed.values())


def apply_sidecar(comic: Comic, side: dict | None) -> None:
    """The link stored in the sidecar: waits in ``book_ref`` until ``regroup`` meets the book."""
    ref = (side or {}).get("book")
    if not isinstance(ref, dict) or comic.book_id:
        return
    name = ref.get("of")
    if isinstance(name, str) and name and name != comic.file_name:
        comic.book_ref = name[:512]
        if ref.get("role") in ROLES:
            comic.file_role = ref["role"]
        if isinstance(ref.get("label"), str):
            comic.attachment_label = ref["label"][:120] or None


def prepare_attachment(comic: Comic, path: Path) -> None:
    """An attachment-only file is never opened: a title from its name, no pages, no online lookups."""
    comic.format = FMT_ATTACHMENT
    if comic.file_role != ROLE_ATTACHMENT:
        comic.file_role = ROLE_ATTACHMENT
    comic.pages_json = "[]"
    comic.page_count = 0
    comic.cover_page = 0
    comic.meta_status = "skipped"
    comic.meta_source = "filename"
    comic.collected_status = "na"
    if "title" not in locked_fields(comic):
        comic.title = file_stem(path.name)
    if not comic.book_id and "series_name" not in locked_fields(comic):
        comic.series_name = file_stem(path.name)
