"""A Dump book's folder as a hint for its cycle (a film, book etc. in a folder of its own may take the
folder's name as its series).

A book file in a folder of its own in the Dump (``Dump/Books/<Folder>/file.epub``, also deeper: the folder is the file's
own parent) gets that folder's name as its cycle proposal (the Books ``Series``, ``services/book_cycles.py``) when
nothing better names one. ``organizer.propose`` calls ``propose_folder_cycle`` with the automatic values, before they
are written, so the order of what wins stays as it was:

* never over the user: an edited series (``edited_json``) is skipped by ``propose`` itself, a typed (locked)
  ``series_name`` here; a locked number or title is never touched;
* never over a cycle of the file itself (its metadata, its name, a sidecar, ``book_titles.scan_fix``): a series that
  is not only the book's own title (``book_cycles.stand_in``) and is not this folder's name;
* never over the library: ``dump_books.adopt`` (a book the Books library has) runs after this and overrides the
  series, as do a frame sibling's edit (``series_lead``) and the library spelling (``series_names.dump_name``).

The folder is no cycle when it is:

* the Dump itself, a kind hint folder (``Dump/Books``), or an attachments folder (``scanner.ATTACHMENT_DIRS``);
* a title folder: the folder holds ONE book (its formats and quality versions count once) and its name is that book's
  title (also "Author - Title", or the file's own name): the folder only confirms the title, and a series the scan
  took from it (``scanner._book_folder_hints``) goes back to the title (no cycle);
* an author folder: its name is one of the book's authors (``authors.author_key``), unless a file name in it says a
  volume number (a scan without any author takes the folder as the author: "Cycle/01 - Title.epub");
* a folder of downloads: its books' known authors share nobody (``mixed_authors``).

Otherwise the folder is a cycle when it holds books of two or more titles, or the file's name says a volume number,
or the file's title or name contains the folder's name ("Cycle - Title" in "Cycle"); a lone book in a folder of an
unrelated name (a download folder) gets no cycle. The volume number comes from the file's name ("tom 2", "Vol. 3",
"cz. II", "02 - Title", "Cycle 02 - Title") when the file gives none, and a title that is only "02 - Title" loses the
number; "101-ideas" and "4-week plan" are titles, unless the folder's files count on ("1-Title", "2-Title"). Several
files of one folder therefore share one cycle proposal and become one cycle frame on the Dump page
(``organizer.dump_group_keys``); the 0.93 book frames (``dump_book_frames``) keep each book's files together inside
it. "Author - Cycle" as a folder name gives the cycle alone.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import FMT_BOOK, KIND_BOOK, ROLE_ATTACHMENT, Comic, Library, OrganizeItem

MAX_VOLUME = 999

# a volume mark and its number: "tom 2", "t. 3", "cz. II", "część 4", "Vol. 5", "Volume 6", "Księga 7", "Book 8",
# "Part 9", "#10"; "Book N" only after a separator or in brackets ("The Jungle Book 2" is a title, as in
# ``books._BOOK_MARK``)
_MARK = r"(?:(?:^|[\s\[(.,_-])(?:tom|t\.|cz\.|cz[eę][sś][cć]|vol\.?|volume|ksi[eę]ga|part|#)" \
        r"|(?:^|[.,:;]\s*|\s-\s*|[\[(]\s*)book)"
_MARKED = re.compile(_MARK + r"\s*(\d{1,3}|[ivxlc]{1,6})(?![\w])", re.IGNORECASE)
# a leading number followed by a separator: "02 - Title", "1. Title", "003_Title", "(02) Title", "[2] Title"; a space
# alone only after a padded number ("01 Title"): "7 Seeds", "100 Bullets" or "451 stopni Fahrenheita" are titles
_LEADING = re.compile(r"^\s*(?:[\[(]\s*0*(\d{1,3})\s*[\])]\s*[-–._:]*\s*|0*(\d{1,3})\s*[-–._:)]+\s*"
                      r"|0+(\d{1,2})\s+(?=\D))(?P<rest>(?!\d)\S.*)?$")
# "101-ideas-for-dinner", "4-week plan", "30_days": a dash or underscore that joins the number to the next word, too
_JOINED = re.compile(r"^\s*([1-9]\d{0,2})[-–_](?=[^\W\d_])")
_TAGS = re.compile(r"\[[^\]]*\]|\{[^}]*\}")
# the volumes a folder holds, at the end of its name: "Cycle (1-3)", "Cycle tom 1-3", "Cycle 1-3"
_RANGE = re.compile(r"\s*(?:[(\[]\s*(?:(?:tomy?|t\.|cz\.|vols?\.?|volumes?|books?|parts?|#)\s*)?0*(\d{1,3})\s*[-–]\s*0*(\d{1,3})"
                    r"\s*[)\]]|[\s,(-](?:tomy?|t\.|cz\.|vols?\.?|volumes?|books?|parts?|#)\s*0*(\d{1,3})\s*[-–]\s*0*(\d{1,3})"
                    r"|\s0*(1)\s*[-–]\s*0*(\d{1,2}))\s*$", re.IGNORECASE)


def _fold(text: str) -> str:
    from .dump_book_frames import _fold as fold

    return re.sub(r"[\W_]+", " ", fold(text or "")).strip()


def clean_folder_name(name: str) -> str:
    """A folder name as a cycle: no "[tags]", no range of volumes at its end ("Cycle (1-3)"), underscores as spaces,
    one space."""
    out = re.sub(r"\s+", " ", _TAGS.sub(" ", name.replace("_", " "))).strip(" -–.")
    if m := _RANGE.search(out):
        first, last = (int(g) for g in m.groups() if g)
        out = out[:m.start()].strip(" -–.,") if first < last and out[:m.start()].strip(" -–.,") else out
    return out or name.strip()


def counts_its_books(stems: list[str]) -> bool:
    """The file names of a folder begin with volume numbers written without a space ("1-Title", "2-Title"): at least
    two of them follow one another. One "101-ideas" or "30-days" is a title."""
    numbers = {int(m.group(1)) for stem in stems if (m := _JOINED.match(stem))}
    return any(n + 1 in numbers for n in numbers)


@functools.lru_cache(maxsize=50_000)
def volume_in_name(stem: str, folder: str | None = None, *, counted: bool = False) -> tuple[str | None, str | None]:
    """(volume number, the rest after a leading number) a book file's name says: "02 - Title" -> ("2", "Title"),
    "Cycle tom 3 - Title" -> ("3", None), "Cycle 04 - Title" in the folder "Cycle" -> ("4", "Title"); (None, None)
    when it says none. A four-digit year is never a volume; nor is a number joined to the next word ("4-week plan"),
    unless ``counted``: the folder's files say so (``counts_its_books``)."""
    from .books import fold_chars, roman_or_int

    text = stem.strip()
    if folder and (words := [w for w in re.split(r"[\W_]+", fold_chars(folder)) if w]):
        # the folder's name leads the file's name: look after it ("Cycle 04 - Title", "Cycle - 04 - Title")
        lead = re.match(r"^[\W_]*" + r"[\W_]+".join(re.escape(w) for w in words) + r"(?![^\W_])", fold_chars(text))
        if lead and lead.end() < len(text):
            after = text[lead.end():].lstrip(" -–._:,")
            if (bare := re.fullmatch(r"0*(\d{1,3})\s*", after)) and 0 < int(bare.group(1)) <= MAX_VOLUME:
                return str(int(bare.group(1))), None  # "Cycle 3"
            n, rest = volume_in_name(after, counted=True)
            if n is not None:
                return n, rest
    if (m := _LEADING.match(text)) and (counted or not _JOINED.match(text)):
        number = int(next(g for g in m.groups()[:3] if g is not None))
        if 0 < number <= MAX_VOLUME and m.group("rest"):
            return str(number), m.group("rest").strip()
    for m in _MARKED.finditer(text):
        number = roman_or_int(m.group(1))
        if number and 0 < number <= MAX_VOLUME:
            return str(number), None
    return None, None


def book_folder(library: Library | None, comic: Comic) -> Path | None:
    """The folder of a Dump book file that may name its cycle: its own parent, inside the Dump, never the Dump itself,
    a kind hint folder (``Dump/Books``) or an attachments folder."""
    from .scanner import ATTACHMENT_DIRS, DUMP_KIND_FOLDERS

    if library is None or not library.is_dump:
        return None
    path = Path(comic.path)
    try:
        parts = path.parent.relative_to(library.path).parts
    except ValueError:
        return None
    if not parts or (len(parts) == 1 and parts[0].lower() in DUMP_KIND_FOLDERS):
        return None
    if parts[-1].lower() in ATTACHMENT_DIRS:
        return None
    return path.parent


def is_book_file(comic: Comic, fmt: str | None = None) -> bool:
    from .book_files import is_attachment_type

    return (fmt or comic.format) == FMT_BOOK and comic.file_role != ROLE_ATTACHMENT \
        and not is_attachment_type(comic.file_name) and comic.book_id is None


def _folder_books(db: Session, comic: Comic, folder: Path) -> list[tuple[str, str | None, str | None]]:
    """(name without its type, title, ``creators_json``) of the book files directly in ``folder``, this one included;
    the proposal's title before the file's. Columns only: every proposal of a big folder asks."""
    from .books import file_stem

    prefix = str(folder).rstrip("/") + "/"
    out, own = [], False
    for row in db.execute(select(Comic.id, Comic.path, Comic.file_name, Comic.original_name, Comic.title, Comic.format,
                                 Comic.file_role, Comic.book_id, Comic.creators_json, OrganizeItem.title.label("said"),
                                 OrganizeItem.format.label("proposed"))
                          .outerjoin(OrganizeItem, OrganizeItem.comic_id == Comic.id)
                          .where(Comic.library_id == comic.library_id, Comic.missing.is_(False),
                                 Comic.trashed.is_(False), Comic.path > prefix, Comic.path < prefix[:-1] + "0")):
        if "/" not in row.path[len(prefix):] and is_book_file(row, row.proposed):
            out.append((file_stem(row.original_name or row.file_name), row.said or row.title, row.creators_json))
            own = own or row.id == comic.id
    if not own:
        out.append((file_stem(comic.original_name or comic.file_name), comic.title, comic.creators_json))
    return out


@functools.lru_cache(maxsize=50_000)
def _names_of(creators_json: str | None) -> tuple[str, ...]:
    from .book_authors import book_names

    return tuple(book_names(Comic(creators_json=creators_json)))


@functools.lru_cache(maxsize=50_000)
def _title_key(title: str | None, stem: str, folder: str, counted: bool = False) -> str:
    """One key per book of a folder: its title folded, without a volume number the name leads with."""
    text = title or volume_in_name(stem, folder, counted=counted)[1] or stem
    return _fold(volume_in_name(text, folder, counted=counted)[1] or text)


def distinct_titles(keys: list[str]) -> int:
    """How many books the title keys name: a key that starts with another ("X Subtitle" and "X") is the same book."""
    found: set[str] = set()
    for key in sorted({k for k in keys if k}, key=len):
        if not any(key[:i] in found for i, ch in enumerate(key) if ch == " "):
            found.add(key)
    return len(found)


def mixed_authors(names: list) -> bool:
    """Books of a folder whose known authors share nobody (books without an author do not count)."""
    from .authors import author_key

    sets = [{author_key(n) for n in group if n} for group in names]
    sets = [x for x in sets if x]
    return len(sets) >= 2 and not set.intersection(*sets)


def _is_title_folder(folder_name: str, title: str | None, stem: str, authors: list[str]) -> bool:
    from .authors import author_key

    names = {_fold(folder_name)}
    if " - " in folder_name:  # "Author - Title" / "Title - Author"
        left, right = (x.strip() for x in folder_name.split(" - ", 1))
        keys = {author_key(a) for a in authors if a}
        if author_key(left) in keys:
            names.add(_fold(right))
        if author_key(right) in keys:
            names.add(_fold(left))
    want = {_fold(x) for x in (title, stem) if x}
    if " - " in stem:  # the file's "Author - Title" / "Title - Author": the title side
        left, right = (x.strip() for x in stem.split(" - ", 1))
        keys = {author_key(a) for a in authors if a}
        want |= {_fold(right)} if author_key(left) in keys else set()
        want |= {_fold(left)} if author_key(right) in keys else set()
    return bool(names & want)


def _without_author(folder_name: str, authors: list[str]) -> str:
    """"Author - Cycle" (or "Cycle - Author") as a cycle: the side that is not one of the book's authors."""
    from .authors import author_key

    if " - " not in folder_name:
        return folder_name
    keys = {author_key(a) for a in authors if a}
    left, right = (x.strip() for x in folder_name.split(" - ", 1))
    if author_key(left) in keys and right:
        return right
    if author_key(right) in keys and left:
        return left
    return folder_name


def propose_folder_cycle(db: Session, item: OrganizeItem, comic: Comic, auto: dict, edited: set[str]) -> str | None:
    """Changes ``auto`` (series, number, title) by the folder's name as the module's text says. Returns what it
    decided ("cycle", "title_folder") or None (the folder says nothing here)."""
    from .book_authors import book_names
    from .book_cycles import stand_in
    from .books import file_stem
    from .filename_parser import series_key
    from .library import locked_fields
    from .organizer import _library

    library_id = item.library_id if "library_id" in edited else auto.get("library_id")
    target = _library(db, library_id)
    if target is None or target.kind != KIND_BOOK or target.is_dump:
        return None
    if not is_book_file(comic, auto.get("format")):
        return None
    folder = book_folder(comic.library, comic)
    if folder is None:
        return None
    locked = locked_fields(comic)
    if "series_name" in locked or "series" in edited:
        return None
    raw = clean_folder_name(folder.name)
    if not _fold(raw):
        return None
    authors = book_names(comic)
    title = auto.get("title") or comic.title
    stem = file_stem(comic.original_name or comic.file_name)
    own = (auto.get("series") or "").strip()
    from_folder = bool(own) and series_key(own) == series_key(raw)
    if own and not from_folder and not stand_in(own, title):
        return None  # the file names its own cycle
    books = _folder_books(db, comic, folder)
    stems = [name for name, _, _ in books]
    counted = counts_its_books(stems)
    titles = distinct_titles([_title_key(own_title, name, raw, counted) for name, own_title, _ in books])
    number, rest = volume_in_name(stem, raw, counted=counted)
    numbered = any(volume_in_name(name, raw, counted=counted)[0] for name in stems)
    if titles <= 1 and number is None and _is_title_folder(raw, title, stem, authors):
        if from_folder and title:
            auto["series"] = title  # the scan read the title folder as a cycle: no cycle after all
        return "title_folder"
    from .authors import author_key

    if author_key(raw) in {author_key(a) for a in authors} and not numbered:
        return None  # an author folder
    if mixed_authors([_names_of(creators) for creators in {creators for _, _, creators in books}]):
        return None  # books of different authors: a folder of downloads, no cycle
    cycle = _without_author(raw, authors)
    words = f" {_fold(cycle)} "
    evidence = titles >= 2 or number is not None \
        or words.strip() != "" and (words in f" {_fold(title or '')} " or words in f" {_fold(stem)} ")
    if not evidence:
        return None
    if _fold(cycle) == _fold(title or "") and titles <= 1:
        return None  # the one book's own title: no cycle
    auto["series"] = cycle
    if number is not None and not auto.get("number") and "number" not in locked and "number" not in edited:
        auto["number"] = number
        if rest and "title" not in locked and "title" not in edited and title \
                and _fold(title) != _fold(rest) and _fold(title).endswith(_fold(rest)) \
                and volume_in_name(title, raw, counted=counted)[0] == number:
            auto["title"] = rest  # "02 - Title" -> "Title" (volume 2)
    return "cycle"


def folder_mates(db: Session, dump: Library, paths) -> set[int]:
    """Dump files waiting in the folders of ``paths`` (directly, never the Dump root or a kind hint folder): a file
    that came or went there may change their folder cycle (``organizer.reproposal_ids`` of a watcher batch)."""
    from .scanner import DUMP_KIND_FOLDERS

    folders: set[str] = set()
    for p in paths:
        parent = Path(p).parent
        try:
            parts = parent.relative_to(dump.path).parts
        except ValueError:
            continue
        if parts and not (len(parts) == 1 and parts[0].lower() in DUMP_KIND_FOLDERS):
            folders.add(str(parent).rstrip("/") + "/")
    out: set[int] = set()
    waiting = OrganizeItem.status.in_(("proposed", "error", "new"))
    for prefix in sorted(folders)[:500]:  # a batch touches a few folders; a huge one is left to the next analysis
        escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        for cid, path in db.execute(select(Comic.id, Comic.path).join(OrganizeItem, OrganizeItem.comic_id == Comic.id)
                                    .where(Comic.library_id == dump.id, Comic.missing.is_(False),
                                           Comic.trashed.is_(False), waiting,
                                           Comic.path.like(escaped + "%", escape="\\"))):
            if "/" not in path[len(prefix):]:
                out.add(cid)
    return out
