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

Whichever file is the main one, the book stays the book: every change of the main file goes through ``_succeed``, which
takes along what the user and the lookups gave the book (services/book_marks.py says what that is). ``book_undo_json``
of a file holds what is needed to take a change back: of a format what it brought into the book when it was linked
(``unlink`` gives it back), of a file that is away (in the trash, missing) that it was the book, and which file stands
in for it (``take_back``: when it returns it is the book again, with everything that changed since).

The link is also written to the file's sidecar ("book": the book's file name), so a rescan after a database
loss brings links made by hand back.
"""

import json
import logging
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, aliased

from ..models import FMT_ATTACHMENT, KIND_BOOK, ROLE_ATTACHMENT, ROLE_FORMAT, Comic, Library
from . import book_marks
from .books import ATTACHMENT_EXTS, BOOK_ARCHIVE_EXTS, BOOK_EXTS, file_ext, file_stem
from .library import (
    BOOK_AI_WAIT,
    assign_series,
    cleanup_empty_series,
    lock,
    locked_fields,
    save_sidecar,
    settle_book_meta,
)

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
        if _stood_in(child) is not None:  # the book itself, away: ``comic`` stood in for it, now it is another book
            detach(child)
            child.book_undo_json = None
        else:
            child.book_id = book.id
        changed = True
    if role == ROLE_FORMAT and comic.book_id != book.id:
        give_up(db, comic)
        bring(db, comic, book)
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
    if comic.meta_status in WAITING:
        comic.meta_status = "skipped"  # 0.29: never asked on its own; it shares the book's AI result
        changed = True
    return changed


def bring(db: Session, comic: Comic, book: Comic) -> None:
    """A book becomes another format of ``book``: its marks (reading status, shelves, highlights, ...) are that book's."""
    brought = book_marks.move(db, comic, book)
    comic.book_undo_json = json.dumps({BROUGHT: brought}, ensure_ascii=False) if brought else None


def give_up(db: Session, comic: Comic) -> None:
    """Before a format leaves its book: what it brought there goes with it, but for what changed since."""
    kept = json.loads(comic.book_undo_json or "{}").get(BROUGHT)
    comic.book_undo_json = None
    if kept and (book := book_of(db, comic)) is not None:
        book_marks.put_back(db, kept, comic, book)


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


def _set_loose(db: Session, comic: Comic) -> dict:
    comic.book_id = None
    comic.version_default = False  # 0.59: the default version of a book it no longer belongs to
    comic.file_role = loose_role(comic)
    comic.attachment_label = None
    comic.book_ref = None
    if comic.library is None:
        return {}
    return assign_series(db, comic, comic.library)  # back in the lists as a book (or a loose attachment) of its own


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


def unlink(db: Session, comic: Comic, *, sidecar: bool = True) -> dict:
    """By hand: the file stands on its own again (a book, or a loose attachment). Returns what the series it went to got
    from it (``library.assign_series``)."""
    if not comic.book_id:
        return {}
    give_up(db, comic)
    given = _set_loose(db, comic)
    lock(comic, LOCK)
    db.flush()
    if sidecar:
        save_sidecar(db, comic)
    return given


def set_label(db: Session, comic: Comic, label: str | None) -> None:
    label = (label or "").strip()[:120] or None
    if comic.attachment_label != label:
        comic.attachment_label = label
        db.flush()
        save_sidecar(db, comic)


def make_main(db: Session, comic: Comic, *, whole: bool = False) -> Comic:
    """Another format becomes the book's own row (shown in the lists, carries the series); the old one becomes
    one of its formats. Returns the previous book. ``whole``: the new file is a copy of the old one, everything known
    about the book stays (``book_marks.hand_over``)."""
    old = book_of(db, comic)
    if old is None or comic.file_role != ROLE_FORMAT:
        raise ValueError("Only another format of a book can become its main file")
    _succeed(db, old, comic, whole=whole)
    lock(comic, LOCK)
    lock(old, LOCK)
    db.flush()
    cleanup_empty_series(db)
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


# --- another main file --------------------------------------------------------------------------------------------

BROUGHT, HEIR, NOW, LOOSED = "brought", "heir", "now", "loosed"  # in ``Comic.book_undo_json``
WAITING = (BOOK_AI_WAIT, "pending", "error")


def _swap(db: Session, old: Comic, new: Comic) -> None:
    """``new`` is the book's own row, ``old`` one of its formats, and what pointed at ``old`` (files in the trash too,
    suggestions) points at ``new``. The rows only: see ``_succeed``."""
    db.flush()
    new.book_id, new.file_role, new.attachment_label = None, "", None
    new.suggested_book_id = new.book_undo_json = None
    for child in db.scalars(select(Comic).where(Comic.book_id == old.id, Comic.id != new.id)):
        child.book_id = new.id
    for waiting in db.scalars(select(Comic).where(Comic.suggested_book_id == old.id, Comic.id != new.id)):
        waiting.suggested_book_id = new.id  # suggestions follow the book, not the file it used to be
    old.book_id, old.file_role, old.series_id, old.suggested_book_id = new.id, ROLE_FORMAT, None, None


def _succeed(db: Session, old: Comic, new: Comic, *, whole: bool = False, away: bool = False) -> dict:
    """``new``, another file of the book ``old``, becomes its main file. What is the book's goes along: marks, facts, the
    place in its series. ``whole``: all it says; ``away``: ``old`` is going away and may return. Otherwise this is how it
    is from now on: no file that is away takes the place back when it returns. Returns what ``take_back`` needs."""
    series_id, waits = old.series_id, old.meta_status in WAITING
    _swap(db, old, new)
    kept = {HEIR: new.id, "marks": book_marks.move(db, old, new),
            "facts": book_marks.hand_over(db, old, new, whole=whole or away)}
    if waits:
        old.meta_status = "skipped"  # the AI is asked about a book once, by its main file
        if new.meta_status == "skipped" and new.library is not None and new.library.kind == KIND_BOOK:
            new.meta_status = "pending"
            settle_book_meta(db, new, new.library)
    if not away:
        book_marks.let_go(old)
        for child in db.scalars(select(Comic).where(Comic.book_id == new.id)):
            if _stood_in(child) is not None:
                child.book_undo_json = None
    if kept["facts"]["cycle"] and series_id is not None:
        new.series_id = series_id
    elif new.library is not None and not new.trashed:
        assign_series(db, new, new.library)
        if series_id is not None:
            _leave_series(db, series_id, new.series_id)
    db.flush()
    return kept


def _leave_series(db: Session, series_id: int, now: int | None) -> None:
    """The book went to another series with its new main file. A series that held only it is gone: its notes and its
    place in the users' lists go along."""
    from .own_files import KIND_SERIES, rehome
    from .queue import rehome_series

    db.flush()
    if now is not None and now != series_id \
            and db.scalar(select(Comic.id).where(Comic.series_id == series_id).limit(1)) is None:
        rehome(db, KIND_SERIES, series_id, now)
        rehome_series(db, series_id, now)


def _stood_in(comic: Comic) -> dict | None:
    """What is kept of a book that is away while another file, or none, stands in for it."""
    kept = json.loads(comic.book_undo_json or "{}")
    return kept if HEIR in kept or LOOSED in kept else None


def release(db: Session, book: Comic) -> None:
    """``book`` is going away (trash, missing on disk) or is away: its first other format takes its place; with no other
    format left the attachments stand on their own (nothing is hidden behind a book that is gone). Both until it returns
    (``take_back``)."""
    rest = children(db, book)
    if not rest:
        return
    formats = [c for c in rest if c.file_role == ROLE_FORMAT]
    kept = _stood_in(book) or {}
    if formats:
        kept |= _succeed(db, book, formats[0], away=True)
    else:
        kept[LOOSED] = kept.get(LOOSED, []) + [[c.id, c.attachment_label] for c in rest]
        for c in rest:
            _set_loose(db, c)
    book.book_undo_json = json.dumps(kept, ensure_ascii=False)
    db.flush()
    for c in rest:
        save_sidecar(db, c)


def detach(comic: Comic) -> None:
    """A file that comes back from the trash or from another library is no part of a book until ``regroup`` finds its
    place: the book it was itself (``take_back``), or the one its name says."""
    kept = _stood_in(comic)
    comic.book_undo_json = json.dumps(kept | {NOW: comic.book_id}, ensure_ascii=False) if kept is not None else None
    comic.book_id, comic.file_role = None, loose_role(comic)


def returning(db: Session, comic: Comic) -> None:
    """A file comes back from the trash into ``comic.library_id``: another file of a book there stays one. Writes nothing
    to the database yet."""
    if comic.book_id is None:
        return
    book = db.get(Comic, comic.book_id)
    if _stood_in(comic) is not None or book is not None and book.library_id != comic.library_id:
        detach(comic)


def take_back(db: Session, comic: Comic) -> list[Comic]:
    """``comic`` was the book until it went away (``release``): it is the book again, with what was changed since on the
    file that stood in for it; that one is its other format again and says what it said before. Returns the files that
    changed."""
    kept = _stood_in(comic)
    if kept is None:
        return []
    now = db.get(Comic, comic.book_id or kept.get(NOW) or 0)
    heir = db.get(Comic, kept.get(HEIR) or 0)
    if now is not None and heir is not None and heir is not now and _stands_for(db, now, heir):
        series_id = now.series_id  # its stand-in went away too: one step after the other
        take_back(db, heir)
        heir.series_id, now = series_id, heir
    comic.book_id, comic.file_role, comic.book_undo_json = None, "", None
    db.flush()
    if now is not None and now.library_id == comic.library_id and now.book_id is None and now is not comic:
        if now.id == kept.get(HEIR):
            series_id = now.series_id
            since = book_marks.give_back(db, now, kept["facts"])
            book_marks.put_back_places(db, kept["marks"], now)
            _swap(db, now, comic)
            book_marks.move(db, now, comic)
            book_marks.receive(db, comic, since)
            if not comic.trashed:
                comic.series_id = series_id or comic.series_id
        else:
            _succeed(db, now, comic)
    if comic.series_id is None and not comic.trashed and comic.library is not None:
        assign_series(db, comic, comic.library)
    for file_id, label in kept.get(LOOSED, []):
        file = db.get(Comic, file_id)
        if file is not None and file.book_id is None and file.library_id == comic.library_id:
            _set_link(db, file, comic, ROLE_ATTACHMENT, label)
    db.flush()
    return [comic, *children(db, comic)]


def _stands_for(db: Session, now: Comic, away: Comic) -> bool:
    """``now`` stands in for ``away``, or for the file that did until it went away as well."""
    seen: set[int] = set()
    while away is not None and away.id not in seen and (kept := _stood_in(away)) is not None:
        seen.add(away.id)
        if kept.get(HEIR) == now.id:
            return True
        away = db.get(Comic, kept.get(HEIR) or 0)
    return False


def before_purge(db: Session, comic: Comic) -> None:
    """The row of a file in the trash is about to go for good. Other files of its book in the trash may still be
    restored: one of them keeps what is the book's, and none points at an id that another item gets."""
    rest = db.scalars(select(Comic).where(Comic.book_id == comic.id).order_by(Comic.id)).all()
    if itself := [c for c in rest if _stood_in(c) is not None]:
        take_back(db, itself[0])
    elif formats := [c for c in rest if c.file_role == ROLE_FORMAT]:
        _succeed(db, comic, formats[0], whole=True)
    else:
        for c in rest:
            detach(c)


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
    by_id = {c.id: c for c in members}

    # 0. files that came back. The book itself is the book again; one of its other files may point at a book that is
    # gone meanwhile, or still away: then it stands in for it
    for c in members:
        if c.book_undo_json and _stood_in(c) is not None:
            changed |= {file.id: file for file in take_back(db, c)}
    for c in members:
        if c.book_id and not _alive(book := db.get(Comic, c.book_id)):
            if book is not None and book.library_id == library.id:
                release(db, book)
            else:
                _set_loose(db, c)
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
        so_far = by_id[main.book_id] if main.book_id is not None else min(
            (c for c in books if c.book_id is None),
            key=lambda c: (c.id not in holding, c.id in holding and c is not main, c.added_at, c.id))
        if so_far is not main:  # a better format than the current book arrived: it takes the book's place
            _succeed(db, so_far, main)
            changed |= {c.id: c for c in (main, *children(db, main))}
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
