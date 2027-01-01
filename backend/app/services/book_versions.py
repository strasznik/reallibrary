"""0.59: one book can be in the same format in up to 3 qualities, each marked with an icon so the reader can
choose which one to read. Books library only (comics unchanged).

A quality version is no model of its own: it is one of the book's files (its own row, ``book_id`` NULL, or another
format of it, ``file_role`` "format", services/book_files.py) that shares its format family with another file of the
book (``family``: EPUB = EPUB/KEPUB, comic archives = CBZ/CBR/CB7/CBT, Kindle = MOBI/AZW/PRC/PDB, AZW3 (its own since 0.74), FB2,
DJVU, else the extension; the families of the 0.56 book duplicates). So:

* one book keeps up to ``MAX_FORMATS`` (4) families and up to ``MAX_VERSIONS`` (3) files per family;
* every file carries an automatic label (services/book_quality.py, job ``book_quality``) and the user's label
  (``Comic.quality_owner``, one of ``OWNER_LABELS``), which wins;
* the default version of a family: the user's pick (``Comic.version_default``), else the best by ``SCORE`` (then
  the book's own row, the larger file, the older row);
* a user's "Read this version" is remembered (table ``book_version_choices``): the reader opens it for that user
  (``read_target``), others get the default. A book read before opens where it was read last (``_opened``).

Size labels ("two or more size options of one format, e.g. High / Medium / Low"): versions of one
format are also labelled by their size relative to each other (``size_labels``: the largest "high", the smallest
"low", what lies between "medium"; equal sizes, within 2%: none). Never stored: computed from the files the book has now, so
a version added or removed changes them at once. The user's label wins and is shown alone; an automatic label
(retail, scan, ...) is shown with the size label next to it; without either the size label is the file's label. The
size label does not move the default version: that stays the user's pick, else the best real label (``SCORE``),
else the book's own row (the file the user had first, with the reading progress), then the larger file.

Where the default counts: OPDS offers the default of each family (``served``; another version is never a second
acquisition link of the same type: Atom allows it, but readers show links by type and would offer two identical
"EPUB" buttons; its "Continue reading" offers the file the user reads instead, services/book_places.py),
Send to Kindle / Kobo send the default (send_reader.book_files), the full-text index reads the
default of the book's family (fulltext.candidates: one copy per book, so no duplicate hits). Reading progress stays
per file: each version has its own position (an EPUB's CFI does not fit another EPUB), a KOReader device syncs the
file it opened by its own hash; the reading status (shelves) counts every file for the book, highlights attach to the
book's own row (services/highlights.py).
"""

import json
import logging

from sqlalchemy import select
from sqlalchemy.orm import Session, lazyload, load_only

from ..models import (
    FMT_ATTACHMENT,
    ROLE_ATTACHMENT,
    ROLE_FORMAT,
    BookVersionChoice,
    Comic,
)

log = logging.getLogger(__name__)

MAX_VERSIONS = 3  # up to 3 qualities of one format
MAX_FORMATS = 4  # 0.29: one book = up to 3 formats; 0.74: 4, with AZW3 a format of its own (EPUB, MOBI, AZW3, PDF)
AUTO_LABELS = ("4k", "hd", "sd", "digital", "scan_hd", "scan", "retail", "converted", "ocr")
OWNER_LABELS = ("high", "medium", "low") + AUTO_LABELS
# how good a label is: the default version is the best one (unknown = between medium and the weak ones)
SCORE = {"high": 100, "4k": 90, "digital": 85, "retail": 85, "hd": 75, "scan_hd": 70, "medium": 50, "sd": 40,
         "converted": 40, "scan": 30, "ocr": 20, "low": 10}
UNKNOWN_SCORE = 45

SAME_FORMAT = "This book already has a file of this type"
TOO_MANY_VERSIONS = "This format of the book already has 3 versions, the most one book keeps"
TOO_MANY_FORMATS = "This book already has 4 formats, the most one book keeps"
NO_SUCH_FORMAT = "A quality version must be the same format as a file of this book"
NOT_A_VERSION = "This file is not a version of a book"
UNKNOWN_LABEL = "Unknown quality label"
VERSION_OF_BOOK = "A quality version of a book"


def family_of_ext(ext: str | None) -> str:
    from .book_duplicates import FAMILIES

    ext = (ext or "").lower()
    return FAMILIES.get(ext, ext.lstrip("."))


def family(comic: Comic) -> str:
    return family_of_ext(comic.file_ext)


def label_of(comic: Comic) -> str | None:
    return comic.quality_owner or comic.quality_label


def score_of(label: str | None) -> int:
    return SCORE.get(label or "", UNKNOWN_SCORE)


def score(comic: Comic) -> int:
    return score_of(label_of(comic))


SIZE_LABELS = ("high", "medium", "low")
SIZE_SAME = 0.02  # files within 2% of each other are the same size: no "high" and "low" between them


def size_labels(versions: list[Comic]) -> dict[int, str]:
    """{comic id: "high" | "medium" | "low"} by file size among the versions of ONE format family: the largest is
    high, the smallest low, the rest medium. Empty for a single file or when every file has the same size (within
    ``SIZE_SAME``: other metadata or a re-zip is no other quality)."""
    steps: list[int] = []  # the sizes that count as different, largest first
    for size in sorted({c.file_size or 0 for c in versions}, reverse=True):
        if not steps or size < steps[-1] * (1 - SIZE_SAME):
            steps.append(size)
    if len(versions) < 2 or len(steps) < 2:
        return {}

    def step(c: Comic) -> int:
        return max(i for i, top in enumerate(steps) if (c.file_size or 0) <= top)

    return {c.id: "high" if step(c) == 0 else "low" if step(c) == len(steps) - 1 else "medium" for c in versions}


def size_labels_of(files: list[Comic]) -> dict[int, str]:
    """``size_labels`` of every family in a book's files (or in a group of copies)."""
    out: dict[int, str] = {}
    for versions in by_family(files).values():
        out |= size_labels(versions)
    return out


def stamp(comic: Comic) -> str:
    return f"{int(comic.file_size or 0)}:{int(comic.file_mtime or 0)}"


def _alive(c: Comic | None) -> bool:
    return c is not None and not c.missing and not c.trashed


def _is_file(c: Comic | None) -> bool:
    return _alive(c) and c.format != FMT_ATTACHMENT and c.file_role != ROLE_ATTACHMENT


def _other_files():
    """The files of a role "format", present on disk."""
    return select(Comic).where(Comic.file_role == ROLE_FORMAT, Comic.missing.is_(False), Comic.trashed.is_(False))


def files_of(db: Session, book: Comic) -> list[Comic]:
    """The book's own row and its other formats (never attachments), the book first."""
    rows = [book] + sorted(db.scalars(_other_files().where(Comic.book_id == book.id)), key=lambda c: c.id)
    return [c for c in rows if _is_file(c)]


def main_of(db: Session, comic: Comic) -> Comic:
    return (db.get(Comic, comic.book_id) if comic.book_id else None) or comic


def by_family(files: list[Comic]) -> dict[str, list[Comic]]:
    out: dict[str, list[Comic]] = {}
    for c in files:
        out.setdefault(family(c), []).append(c)
    return out


def ranked(versions: list[Comic], main_id: int | None = None) -> list[Comic]:
    """Best first: the label's score, then the book's own row, the larger file, the older row."""
    return sorted(versions, key=lambda c: (-score(c), c.id != main_id, -(c.file_size or 0), c.id))


def default_of(versions: list[Comic], main_id: int | None = None) -> Comic | None:
    if not versions:
        return None
    picked = [c for c in versions if c.version_default]
    return min(picked, key=lambda c: c.id) if picked else ranked(versions, main_id)[0]


def served(files: list[Comic], main_id: int | None = None, exts: set[str] | None = None) -> list[Comic]:
    """One file per family: its default version (``exts``: only files of those types; the default when allowed,
    else the best allowed one). In the order the families first appear."""
    out = []
    for versions in by_family(files).values():
        allowed = [c for c in versions if not exts or c.file_ext in exts]
        if not allowed:
            continue
        default = default_of(versions, main_id)
        out.append(default if default in allowed else ranked(allowed, main_id)[0])
    return out


def served_ids(files: list[Comic], main_id: int | None = None) -> set[int]:
    return {c.id for c in served(files, main_id)}


def versions_of(db: Session, comic: Comic) -> list[Comic]:
    """The files of ``comic``'s book of its family (itself included)."""
    main = main_of(db, comic)
    return [c for c in files_of(db, main) if family(c) == family(comic)]


def is_version(db: Session, comic: Comic) -> bool:
    return len(versions_of(db, comic)) > 1


# --- limits --------------------------------------------------------------------------------------------------------

def check_room(files: list[Comic], ext: str, *, version: bool | None = None) -> None:
    """A file of type ``ext`` may join a book holding ``files``. ``version`` True: it must be another version of a
    format the book has; False: a new format (0.29's "another format": a family the book does not have yet); None:
    either. Raises ValueError with the reason."""
    fam = family_of_ext(ext)
    families = by_family(files)
    if fam in families:
        if version is False:
            raise ValueError(SAME_FORMAT)
        if len(families[fam]) >= MAX_VERSIONS:
            raise ValueError(TOO_MANY_VERSIONS)
        return
    if version is True:
        raise ValueError(NO_SUCH_FORMAT)
    if len(families) >= MAX_FORMATS:
        raise ValueError(TOO_MANY_FORMATS)


def room(db: Session, book: Comic, ext: str) -> dict:
    """What the Dump card and the Duplicates group show: the book's versions of ``ext``'s family and whether one
    more fits."""
    files = files_of(db, book)
    versions = by_family(files).get(family_of_ext(ext), [])
    return {"versions": len(versions), "room": len(versions) < MAX_VERSIONS}


# --- the user's choices -------------------------------------------------------------------------------------------

def set_default(db: Session, comic: Comic, on: bool = True) -> None:
    """The user's default version of the family (``on`` False: back to the automatic pick)."""
    from .library import save_sidecar

    versions = versions_of(db, comic)
    if len(versions) < 2:
        raise ValueError(NOT_A_VERSION)
    for c in versions:
        c.version_default = bool(on and c.id == comic.id)
    db.flush()
    for c in versions:
        save_sidecar(db, c)


def set_quality(db: Session, comic: Comic, label: str | None) -> None:
    """The user's label (locked: the automatic one is still measured and shown, but this one counts); None or ""
    = the automatic label again."""
    from .library import save_sidecar

    label = (label or "").strip().lower() or None
    if label is not None and label not in OWNER_LABELS:
        raise ValueError(UNKNOWN_LABEL)
    if comic.quality_owner != label:
        comic.quality_owner = label
        db.flush()
        save_sidecar(db, comic)


def choose(db: Session, user_id: int, comic: Comic) -> None:
    """A user's "Read this version": remembered per user, book and family."""
    main = main_of(db, comic)
    fam = family(comic)
    row = db.scalar(select(BookVersionChoice).where(BookVersionChoice.user_id == user_id,
                                                    BookVersionChoice.book_id == main.id,
                                                    BookVersionChoice.family == fam))
    if row is None:
        db.add(BookVersionChoice(user_id=user_id, book_id=main.id, family=fam, comic_id=comic.id))
    elif row.comic_id != comic.id:
        row.comic_id = comic.id
    db.flush()


def choices(db: Session, user_id: int | None, book: Comic) -> dict[str, int]:
    if not user_id:
        return {}
    return {fam: cid for fam, cid in db.execute(select(BookVersionChoice.family, BookVersionChoice.comic_id).where(
        BookVersionChoice.user_id == user_id, BookVersionChoice.book_id == book.id))}


def read_target(db: Session, book: Comic, user_id: int | None = None, files: list[Comic] | None = None) -> Comic:
    """The file the reader opens for the book's own format: the user's chosen version while it is still one of the
    book's files, else the default (the user's, else the best)."""
    files = files if files is not None else files_of(db, book)
    versions = [c for c in files if family(c) == family(book)]
    if len(versions) < 2:
        return book
    chosen = choices(db, user_id, book).get(family(book))
    hit = next((c for c in versions if c.id == chosen), None)
    return hit or default_of(versions, book.id) or book


# --- what the book page shows ----------------------------------------------------------------------------------------

def basis_of(comic: Comic) -> dict | None:
    try:
        return json.loads(comic.quality_basis) if comic.quality_basis else None
    except ValueError:
        return None


def quality_dict(comic: Comic, size: str | None = None) -> dict:
    """``size``: the file's size label among its book's versions of the format (``size_labels``). ``label`` is what
    the file is called: the user's label, else the automatic one, else the size label (``source`` says which)."""
    source = "owner" if comic.quality_owner else "auto" if comic.quality_label else "size" if size else None
    return {"label": label_of(comic) or size, "auto": comic.quality_label, "owner": comic.quality_owner,
            "size": size, "source": source,
            "basis": basis_of(comic), "measured": comic.quality_stamp == stamp(comic) if comic.quality_stamp else False}


def _opened(db: Session, book: Comic, user_id: int | None, files: list[Comic], place) -> Comic:
    """What the reader opens for the book: the file of the newest place (``book_places``), so reading goes on there.
    ``read_target`` without a place, for a place the browser cannot open, and after a "Read this version" picked
    since."""
    from . import book_places

    target = read_target(db, book, user_id, files)
    if place is None or place[0].id == target.id or not book_places.opens_here(place[0]):
        return target
    picked = db.scalar(select(BookVersionChoice.updated_at).where(
        BookVersionChoice.user_id == user_id, BookVersionChoice.book_id == book.id,
        BookVersionChoice.comic_id == target.id))
    return target if picked is not None and picked >= place[1].updated_at else place[0]


def view(db: Session, book: Comic, user_id: int | None = None) -> dict:
    """{"families": {family: {"default_id", "chosen_id", "auto_default", "ids": [...best first]}}, "read_id", "place"}:
    only families with two or more versions; ``read_id`` = what the reader opens for this user; ``place`` = (file,
    progress) of the newest place in any file of the book, or None."""
    from . import book_places

    files = files_of(db, book)
    chosen = choices(db, user_id, book)
    out: dict[str, dict] = {}
    for fam, versions in by_family(files).items():
        if len(versions) < 2:
            continue
        default = default_of(versions, book.id)
        ids = {c.id for c in versions}
        out[fam] = {"default_id": default.id if default else None,
                    "auto_default": not any(c.version_default for c in versions),
                    "chosen_id": chosen.get(fam) if chosen.get(fam) in ids else None,
                    "ids": [c.id for c in ranked(versions, book.id)],
                    "max": MAX_VERSIONS}
    place = book_places.newest(db, files, user_id) if len(files) > 1 else None
    return {"families": out, "read_id": _opened(db, book, user_id, files, place).id, "place": place}


# --- measuring -----------------------------------------------------------------------------------------------------

def needs_measure(comic: Comic) -> bool:
    return comic.quality_stamp != stamp(comic)


def pending_ids(db: Session) -> list[int]:
    """Files of a family with two or more versions whose label was not measured on the file as it is now. Database
    only, asked every five minutes: the files of all books at once, without the big columns (one left out here is read
    from the row when it is asked for)."""
    light = (load_only(Comic.book_id, Comic.file_role, Comic.format, Comic.file_ext, Comic.file_size, Comic.file_mtime,
                       Comic.missing, Comic.trashed, Comic.quality_stamp),
             lazyload(Comic.library), lazyload(Comic.tags))
    others: dict[int, list[Comic]] = {}
    for c in db.scalars(_other_files().where(Comic.book_id.is_not(None)).order_by(Comic.id).options(*light)):
        others.setdefault(c.book_id, []).append(c)
    book_ids = sorted(others)
    out: list[int] = []
    for n in range(0, len(book_ids), 500):
        for book in db.scalars(select(Comic).where(Comic.id.in_(book_ids[n:n + 500])).options(*light)):
            if not _alive(book):
                continue
            for versions in by_family([c for c in (book, *others[book.id]) if _is_file(c)]).values():
                if len(versions) > 1:
                    out += [c.id for c in versions if needs_measure(c)]
    return sorted(out)


def queue_measure(ids: list[int] | None = None, *, by_owner: bool = False) -> int | None:
    from .. import jobs

    return jobs.enqueue("book_quality", {"comic_ids": sorted(set(ids))} if ids else {}, by_owner=by_owner)


def queue_if_due() -> int | None:
    from ..db import session_scope
    from ..jobs import files_there

    with session_scope() as db:
        ids = files_there(db, pending_ids(db))
    return queue_measure(ids) if ids else None


def measure_one(comic: Comic) -> tuple[str | None, str, str]:
    """(label, basis JSON, stamp) of the file as it is now. Reads the file."""
    from .book_quality import measure_comic

    label, basis = measure_comic(comic)
    return label, basis, stamp(comic)


# --- adding a version ----------------------------------------------------------------------------------------------

def add_version(db: Session, comic: Comic, book: Comic) -> None:
    """``comic`` becomes another quality version of ``book`` (a hand link: locked, in the sidecar). Raises
    ValueError when the format is not the book's or its family is full."""
    from . import book_files

    book = main_of(db, book)
    check_room(files_of(db, book), comic.file_ext, version=True)
    book_files.link(db, comic, book, ROLE_FORMAT)


def settle_groups(db: Session, comic_ids: list[int], statuses: tuple[str, ...] = ("pending",)) -> int:
    """Pending duplicate groups holding ``comic_ids`` with fewer than two book rows left (the rest became versions):
    resolved (0.66: ``statuses`` also "ignored" for the automatic link: the pair is no question any more). Returns
    how many."""
    from ..models import DuplicateGroup, DuplicateMember, utcnow

    if not comic_ids:
        return 0
    groups = db.scalars(select(DuplicateGroup).join(DuplicateMember, DuplicateMember.group_id == DuplicateGroup.id)
                        .where(DuplicateMember.comic_id.in_(comic_ids), DuplicateGroup.status.in_(statuses)).distinct())
    n = 0
    for g in groups:
        left = [m.comic for m in g.members if _alive(m.comic) and m.comic.book_id is None]
        if len(left) < 2:
            g.status, g.resolved_at = "resolved", utcnow()
            n += 1
    return n


# --- Duplicates: "Keep as quality versions" ------------------------------------------------------------------------

NOT_BOOKS = "Only a group of books can be kept as quality versions"
IN_DUMP = "A copy waiting in the Dump: accept it first (the Dump offers to add it as a quality version)"
ALL_IN_DUMP = "Every copy is still in the Dump: accept one of them first"
DUMP_NO_PROPOSAL = "The copy in the Dump has no proposal yet: wait for the Dump to finish reading it"
DUMP_BEING_ACCEPTED = "The copy in the Dump is being accepted right now"
DUMP_TO_TRASH = "The copy in the Dump is waiting for the trash"
DUMP_NO_TARGET = "The copy in the Dump has no target library selected: set it on the Dump page"
DUMP_OTHER_LIBRARY = "The copy in the Dump is going to another library than the book"
DUMP_UNREADABLE = "The copy in the Dump could not be read"
OTHER_LIBRARY = "The copies are in different libraries"
TWO_BOOKS_WITH_FILES = "Two of the copies carry other files of their own: link them on the book page"
NOT_SAME_FAMILY = "The copies are of different formats"


def versions_plan(db: Session, group) -> dict:
    """{"ok", "reason", "book_id", "join": [ids], "accept": [{"comic_id", "item_id"}]}: what "Keep as quality
    versions" would do to a duplicates group (book_isbn / book_title / book_edition): every library copy joins the
    one that carries other files of the book (else the best ranked one) as another version of its format, within
    ``MAX_VERSIONS``; a copy still in the Dump (``accept``) is accepted into the library as a version of that book,
    the way the Dump's "Add as another quality version" does it."""
    from .book_duplicates import is_book_reason

    if not is_book_reason(group.reason):
        return {"ok": False, "reason": NOT_BOOKS, "book_id": None, "join": [], "accept": []}
    return plan_members(db, [m.comic for m in group.members if _alive(m.comic) and m.comic.book_id is None],
                        dump=True)


def dump_blocker(db: Session, comic: Comic, book: Comic) -> tuple[str | None, int | None]:
    """(why a Dump copy cannot be accepted as a version of ``book`` now, its proposal's id): the checks the Dump's
    own accept makes (``api.manage.apply_items``), read from the database."""
    from ..models import OrganizeItem
    from . import dump_actions

    item = db.scalar(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id))
    if comic.error or comic.read_pending or comic.unpack_status in ("pending", "failed"):
        return DUMP_UNREADABLE, None
    if item is None:
        return DUMP_NO_PROPOSAL, None
    if item.status in ("queued", "applied"):
        return DUMP_BEING_ACCEPTED, item.id
    if item.status == "trashed" or comic.id in dump_actions.pending_trash(db):
        return DUMP_TO_TRASH, item.id
    if not item.dest_path or item.library_id is None:
        return DUMP_NO_TARGET, item.id
    if item.library_id != book.library_id:
        return DUMP_OTHER_LIBRARY, item.id
    return None, item.id


def plan_members(db: Session, members: list[Comic], *, dump: bool = False) -> dict:
    """``versions_plan`` of a list of loose book rows (0.66: also the automatic link of ``link_same_books``, which
    never takes a copy out of the Dump: ``dump`` False)."""
    from .book_duplicates import has_children
    from .book_duplicates import ranked as book_ranked
    from .book_files import applies

    out = {"ok": False, "reason": None, "book_id": None, "join": [], "accept": []}
    if len(members) < 2:
        out["reason"] = NOT_BOOKS
        return out
    waiting = [c for c in members if c.library is None or c.library.is_dump]
    shelf = [c for c in members if c not in waiting]
    if waiting and not dump:
        out["reason"] = IN_DUMP
        return out
    if not shelf:
        out["reason"] = ALL_IN_DUMP
        return out
    if len({c.library_id for c in shelf}) > 1 or not applies(shelf[0].library):
        out["reason"] = OTHER_LIBRARY
        return out
    if len({family(c) for c in members}) > 1:
        out["reason"] = NOT_SAME_FAMILY
        return out
    holders = [c for c in shelf if has_children(c)]
    if len(holders) > 1:
        out["reason"] = TWO_BOOKS_WITH_FILES
        return out
    target = holders[0] if holders else book_ranked(shelf)[0]
    joining = [c for c in shelf if c.id != target.id]
    have = len(by_family(files_of(db, target)).get(family(target), []))
    if have + len(joining) + len(waiting) > MAX_VERSIONS:
        out["reason"] = TOO_MANY_VERSIONS
        return out
    accept = []
    for c in waiting:
        why, item_id = dump_blocker(db, c, target)
        if why:
            out["reason"] = why
            return out
        accept.append({"comic_id": c.id, "item_id": item_id})
    out |= {"ok": True, "book_id": target.id, "join": [c.id for c in joining], "accept": accept}
    return out


def keep_as_versions(db: Session, group) -> dict:
    """Links the library copies now. The Dump copies of the plan (``accept``) are the caller's: they go through the
    Dump's accept (a ``dump_apply`` job with ``as_versions``), which closes the group when it has filed them."""
    plan = versions_plan(db, group)
    if not plan["ok"]:
        raise ValueError(plan["reason"])
    book = db.get(Comic, plan["book_id"])
    for cid in plan["join"]:
        add_version(db, db.get(Comic, cid), book)
    settle_groups(db, [book.id, *plan["join"]])
    db.flush()
    return plan


# --- 0.66: the same book in the same format is a version, not a duplicate ------------------------------------------
# The Duplicates page: the same book in different sizes must not be suggested as a duplicate.
# Two loose book rows of one Books library that are one book (``same_book``: the same primary ISBN, or no ISBN on one
# side and the same folded title + author entity with nothing saying they are other editions) in one format family,
# with other bytes, are linked by the duplicate detection as quality versions of one book (``plan_members``: the main
# row is the one carrying other files of the book, else the best ranked one; ``MAX_VERSIONS``) instead of making a
# duplicates group. Never: the same bytes (a real duplicate), bytes not known yet (no hash), two primary ISBNs that
# differ (another edition: the 0.56 edition group stays, even when one names the other as an alternate: copyright
# pages list the previous edition), another known language, a copy in the Dump (the Dump card proposes the join), a
# file the user took out of a book (``book_files.LOCK`` on a loose row: his unlink is remembered in the database and
# the sidecar, so it is never linked back). The link is a normal one (locked, in the sidecars): "Unlink" on the book
# page undoes it, and the log names every link.

AUTO_REASONS = ("book_isbn", "book_title", "book_edition")


def same_book(a: Comic, b: Comic, authors: dict[str, int] | None = None) -> bool:
    """One book: the same primary ISBN; two different primary ISBNs never; else the same title and author (0.56
    ``identity``) and nothing saying they are other editions (years, printed page counts). Never two volumes, whatever
    they share: a set's ISBN, the cycle's name as the title."""
    from .book_duplicates import PAGES_CLOSE, identity, other_edition
    from .book_identity import volumes_differ

    if volumes_differ(a, b):
        return False
    if a.isbn and b.isbn:
        return a.isbn == b.isbn
    key = identity(a, authors)
    if key is None or key != identity(b, authors) or other_edition(a, b):
        return False
    if a.print_pages and b.print_pages:
        return abs(a.print_pages - b.print_pages) <= PAGES_CLOSE * max(a.print_pages, b.print_pages)
    return True


def other_bytes(a: Comic, b: Comic) -> bool:
    """Known to be other files: a full or a quick hash differs (the same quick hash got its full hash in the
    detection's first pass). Unknown (no hash yet): not known, so no automatic link."""
    if a.full_hash and b.full_hash:
        return a.full_hash != b.full_hash
    return bool(a.quick_hash and b.quick_hash and a.quick_hash != b.quick_hash)


def taken_out(comic: Comic) -> bool:
    """The user unlinked this file from a book (or dismissed a suggestion): a loose row locked "book"."""
    from .book_files import LOCK
    from .library import locked_fields

    return comic.book_id is None and LOCK in locked_fields(comic) and not _has_files(comic)


def _has_files(comic: Comic) -> bool:
    from .book_duplicates import has_children

    return has_children(comic)


def _library_book(comic: Comic) -> bool:
    from .book_duplicates import is_book_row
    from .book_files import applies

    return _alive(comic) and comic.book_id is None and applies(comic.library) and is_book_row(comic)


def version_pair(a: Comic, b: Comic, authors: dict[str, int] | None = None) -> bool:
    """``a`` and ``b`` are two quality versions of one book the detection links by itself."""
    if not (_library_book(a) and _library_book(b)) or a.library_id != b.library_id or family(a) != family(b):
        return False
    if a.language and b.language and a.language != b.language:
        return False  # one file = one language: a translation is another book
    if not other_bytes(a, b) or not same_book(a, b, authors):
        return False
    return not (taken_out(a) or taken_out(b))


def one_book_checker(db: Session, comics: list[Comic]):
    """For the comic reasons of the detection (same issue, similar cover): ``check(a, b)`` is True when both are
    loose book rows of one Books library and one book (any format family): the book reasons handle them (a version
    is linked, another format is never a duplicate)."""
    from .book_duplicates import author_ids, is_book_row

    books = [c for c in comics if is_book_row(c)]
    authors = author_ids(db, books) if books else {}

    def check(a: Comic, b: Comic) -> bool:
        return _library_book(a) and _library_book(b) and a.library_id == b.library_id and same_book(a, b, authors)

    return check


def _components(rows: list[Comic], linked) -> list[list[Comic]]:
    parent = {c.id: c.id for c in rows}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for n, a in enumerate(rows):
        for b in rows[n + 1:]:
            if linked(a, b):
                parent[find(a.id)] = find(b.id)
    out: dict[int, list[Comic]] = {}
    for c in rows:
        out.setdefault(find(c.id), []).append(c)
    return [g for g in out.values() if len(g) > 1]


def link_same_books(db: Session, groups: list[tuple[str, list[int]]]) -> tuple[list[tuple[str, list[int]]], list[int]]:
    """The detection's book groups (``AUTO_REASONS``) whose copies are versions of one book (``version_pair``) are
    linked as such; returns the groups left (the copies still loose, two or more) and the ids that joined a book.
    A set that does not fit (``plan_members``: the format already has 3 versions, two copies carry files of their
    own) stays a group, logged with the reason."""
    from .book_duplicates import author_ids

    rows = {i: db.get(Comic, i) for reason, ids in groups if reason in AUTO_REASONS for i in ids}
    authors = author_ids(db, [c for c in rows.values() if c is not None])
    joined: list[int] = []
    out: list[tuple[str, list[int]]] = []
    for reason, ids in groups:
        if reason not in AUTO_REASONS:
            out.append((reason, ids))
            continue
        loose = [rows[i] for i in ids if rows.get(i) is not None and rows[i].book_id is None]
        for part in _components(loose, lambda a, b: version_pair(a, b, authors)):
            plan = plan_members(db, part)
            if not plan["ok"]:
                log.info("Book versions: %s not linked as versions of one book: %s",
                         ", ".join(f"{c.id} {c.file_name}" for c in part), plan["reason"])
                continue
            book = db.get(Comic, plan["book_id"])
            for cid in plan["join"]:
                comic = db.get(Comic, cid)
                try:
                    add_version(db, comic, book)
                except ValueError as exc:
                    log.info("Book versions: %s %s not linked to book %s: %s", cid, comic.file_name, book.id, exc)
                    continue
                joined.append(cid)
                log.info("Book versions: %s %s joined book %s %s as a quality version (%s); \"Unlink\" on the book "
                         "page undoes it", cid, comic.file_name, book.id, book.file_name,
                         "same ISBN" if comic.isbn and comic.isbn == book.isbn else "same title and author")
        left = [i for i in ids if rows.get(i) is not None and rows[i].book_id is None]
        if len(left) > 1:
            out.append((reason, left))
    if joined:
        books = {db.get(Comic, i).book_id for i in joined}
        settle_groups(db, [*joined, *books], ("pending", "ignored"))
        db.flush()
    return out, joined


# --- the Dump: "Add as another quality version" --------------------------------------------------------------------

def dump_hint(db: Session, comic: Comic) -> dict | None:
    """A Dump e-book the duplicate detection put next to a library book of the same format (a pending ``book_isbn``
    / ``book_title`` group): the book, its versions of that format and whether one more fits. Database only."""
    from ..models import DuplicateGroup, DuplicateMember

    if comic.format != "book" or comic.book_id is not None:
        return None
    groups = db.scalars(select(DuplicateGroup).join(DuplicateMember, DuplicateMember.group_id == DuplicateGroup.id)
                        .where(DuplicateMember.comic_id == comic.id, DuplicateGroup.status == "pending",
                               DuplicateGroup.reason.in_(("book_isbn", "book_title"))))
    for g in groups:
        for m in g.members:
            other = m.comic
            if other is None or other.id == comic.id or not _alive(other) or other.library is None \
                    or other.library.is_dump or other.library.kind != "book" or other.book_id is not None:
                continue
            if family(other) != family(comic):
                continue
            info = room(db, other, comic.file_ext)
            return {"book_id": other.id, "title": other.title or other.series_name or other.file_name,
                    "family": family(comic), "format": comic.file_ext.lstrip(".").upper(), **info}
    return None


def size_preview(db: Session, book: Comic, comic: Comic) -> dict:
    """The Dump card: the size label ``comic`` would get as one more version of ``book``'s format, and the sizes and
    labels the book's versions of that format would then have ({"size_label", "book_sizes": [{id, size, label}]})."""
    versions = [c for c in files_of(db, main_of(db, book)) if family(c) == family(comic) and c.id != comic.id]
    labels = size_labels([*versions, comic])
    return {"size_label": labels.get(comic.id),
            "book_sizes": [{"id": c.id, "size": c.file_size or 0, "label": labels.get(c.id)} for c in versions]}


def parse_pairs(values: list[str] | None) -> dict[int, int]:
    """The Dump accept's ``as_versions`` ("item_id:book_id" strings: job params merge lists of plain values)."""
    out: dict[int, int] = {}
    for v in values or []:
        try:
            item_id, book_id = (int(x) for x in str(v).split(":", 1))
        except ValueError:
            continue
        out[item_id] = book_id
    return out
