""""download all books" as one ZIP, streamed.

One click in a Books library downloads the whole Books collection as ONE ZIP, made on the fly while it is sent:
nothing is written to the disk (no temporary file, nothing to clean up), every book file is read once.

What goes in (``plan``):

* every book of the enabled Books libraries (never the Dump, never a switched-off library: those are hidden from
  everyone), its own row neither trashed nor missing;
* ONE file per book: its EPUB (family "epub": EPUB or KEPUB); a book without one gives its Kindle file (family
  "kindle": MOBI, AZW, PRC, PDB), else its AZW3 (its own family since 0.74, but the same Kindle line); else the book is
  left out. ``only_epub`` (the "Only EPUB (Xteink)" option, CrossPoint reads EPUB only): EPUB/KEPUB or nothing. PDFs, CBZs, FB2 and attachments never go in, nor a second format of the same book;
* of the chosen family the version the reader opens for the person downloading (``book_versions``: their "Read this
  version" while it is still one of the book's files, else the book's default version: the user's pick, else the
  best). The choice is per user, so it costs one query for all books;
* the file must exist when the download starts (checked with one ``stat`` per file; a file gone from the disk is left
  out, logged). Its size then is what the ZIP promises.

Where it goes (``arc_name``): ``<Type>/<Author>/<Cycle>/<NN - Title>.<ext>``, or ``<Type>/<Author>/<Title>.<ext>``
for a book without a cycle. Type = the book's type (``Comic.book_type``), else "Uncategorized"; Author = the book's
first author as the library files it (``book_folders.first_author``: the author entity's display name, the first
person of "A; B"), else "Unknown author"; Cycle = the book's series when it is more than the stand-in of its title
(``book_cycles.stand_in``), NN = its volume (``book_file_names.volume_label``: "3" -> "03"), no prefix without one.
The words for "no type" / "unknown author" follow the page's language (``WORDS``). Every part is made safe for
Windows, macOS and Linux (``safe_part``) and two books that would share a path get " (2)", " (3)" (compared without
case: Windows and macOS file systems ignore it).

The files are copied byte for byte (stored, never rewritten): KOSync "Binary" document matching (an MD5 of the file's
bytes, KOReader / CrossPoint) finds the same book again; only the file names differ from the library's.

How it is sent (``ZipStream``): a plain ZIP, entries STORED (an EPUB is already compressed), UTF-8 names (flag bit
11), CRC-32 and sizes in a data descriptor after each file (so the CRC is computed while the bytes go out, the file
is read once), ZIP64 records where an offset or the archive passes 4 GiB (a whole library easily does). Every header's
length is known in advance, so ``length`` is the exact Content-Length and the browser shows real progress.

A file that changes while the download runs: each file is opened at its turn and its size checked against the plan;
a file gone, or another size by then, ends the download with an error (the browser marks it failed, a retry makes a
new plan) instead of sending a ZIP that is broken or does not match its promised length. Bytes of a file opened before
it was replaced still come from the opened copy (renames swap the name, not the open file).
"""

from __future__ import annotations

import logging
import os
import re
import struct
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from datetime import date
from typing import Iterator

from sqlalchemy import select
from sqlalchemy.orm import lazyload, load_only, selectinload, Session

from ..models import FMT_ATTACHMENT, KIND_BOOK, ROLE_ATTACHMENT, ROLE_FORMAT, BookVersionChoice, Comic, Library, User

log = logging.getLogger(__name__)

# the formats a book is exported in, best first: one file per book, from the first family the book has
FAMILY_ORDER = ("epub", "kindle", "azw3")
EPUB_ONLY = ("epub",)  # "Only EPUB (Xteink)": readers with CrossPoint firmware (e.g. an Xteink X4) read EPUB only
WORDS = {
    "en": {"type": "Uncategorized", "author": "Unknown author", "title": "Untitled", "zip": "books"},
    "pl": {"type": "Bez kategorii", "author": "Nieznany autor", "title": "Bez tytułu", "zip": "ksiazki"},
}
# SD cards (FAT32/exFAT) and Windows: a name at most 255 characters, a whole path about 255-260. A folder name at most
# FOLDER_CHARS characters, a file name NAME_CHARS (three folders + a file stay under 240), and at most PART_BYTES UTF-8
# bytes each (Linux: 255 bytes)
FOLDER_CHARS = 50
NAME_CHARS = 80
PART_CHARS = NAME_CHARS
PART_BYTES = 200
CHUNK = 1024 * 1024
NOT_IN_PLAN = "A book file changed while the download ran"
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.IGNORECASE)


def words(lang: str | None) -> dict[str, str]:
    return WORDS.get((lang or "").lower()[:2], WORDS["en"])


def zip_name(lang: str | None, today: date | None = None, *, only_epub: bool = False) -> str:
    mode = "-epub" if only_epub else ""
    return f"RealLibrary-{words(lang)['zip']}{mode}-{(today or date.today()).isoformat()}.zip"


# --- names -----------------------------------------------------------------------------------------------------------

def _fit(text: str, chars: int, max_bytes: int) -> str:
    text = text[:chars]
    while len(text.encode("utf-8")) > max_bytes:
        text = text[:-1]
    return text


def safe_part(text: str | None, fallback: str = "_", *, chars: int = PART_CHARS, max_bytes: int = PART_BYTES) -> str:
    """One folder or file-name part that every system accepts: no / \\ : * ? " < > |, no control characters, no
    leading dots (hidden), no trailing dots or spaces (Windows drops them), not a reserved Windows device name, NFC
    (one spelling of "ż" on every system), at most ``chars`` characters and ``max_bytes`` UTF-8 bytes. Letters of any
    language stay. ":" and the slashes become " -" / "-" like the library's own file names (organizer._safe_component),
    so "Diuna: Mesjasz" reads "Diuna - Mesjasz"."""
    text = unicodedata.normalize("NFC", text or "")
    text = re.sub(r"[\t\n\r\v\f]", " ", text)
    text = text.replace(":", " -").replace("/", "-").replace("\\", "-")
    text = re.sub(r'[*?"<>|\x00-\x1f\x7f]', "", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = _fit(text.lstrip(". ").rstrip(". "), chars, max_bytes).rstrip(". ")
    if not text:
        return fallback
    if _RESERVED.match(text):
        text = f"{text}_"
    return text


def volume_prefix(number: str | None) -> str:
    from .book_file_names import volume_label

    label = safe_part(volume_label(number), "") if (number or "").strip() else ""
    return f"{label} - " if label else ""


def arc_name(*, book_type: str | None, author: str | None, cycle: str | None, number: str | None, title: str | None,
             ext: str, lang: str | None = None) -> str:
    """The path of one book in the ZIP (before clashes are numbered)."""
    from .book_cycles import stand_in

    w = words(lang)
    title_text = (title or "").strip() or (cycle or "").strip() or w["title"]
    in_cycle = bool((cycle or "").strip()) and not stand_in(cycle, title_text)
    ext = safe_part(ext.lower().lstrip("."), "", chars=12)
    ext = f".{ext}" if ext else ""
    stem = (volume_prefix(number) if in_cycle else "") + title_text
    parts = [safe_part(book_type, w["type"], chars=FOLDER_CHARS), safe_part(author, w["author"], chars=FOLDER_CHARS)]
    if in_cycle:
        parts.append(safe_part(cycle, w["title"], chars=FOLDER_CHARS))
    parts.append(safe_part(stem, w["title"], chars=NAME_CHARS - len(ext), max_bytes=PART_BYTES - len(ext.encode())) + ext)
    return "/".join(parts)


def unique_names(names: list[str]) -> list[str]:
    """The same list with clashes numbered " (2)", " (3)" before the extension. Compared without case and with one
    spelling per folder: the first spelling of a folder ("Fantasy" vs "fantasy") is used for every later path in it, so
    the tree unpacks the same on a case-insensitive disk."""
    folders: dict[str, str] = {}  # folded folder path -> its first spelling
    taken: set[str] = set()
    out = []
    for name in names:
        *dirs, base = name.split("/")
        spelled = []
        for i in range(len(dirs)):
            key = "/".join(dirs[: i + 1]).casefold()
            prefix = folders.setdefault(key, "/".join(spelled + [dirs[i]]))
            spelled = prefix.split("/")
        stem, dot, ext = base.rpartition(".")
        if not dot:
            stem, ext = base, ""
        ext = f".{ext}" if dot else ""
        candidate, n = base, 1
        while ("/".join(spelled + [candidate])).casefold() in taken:
            n += 1
            suffix = f" ({n})"
            room = suffix + ext
            candidate = _fit(stem, NAME_CHARS - len(room), PART_BYTES - len(room.encode())).rstrip(". ") + room
        full = "/".join(spelled + [candidate])
        taken.add(full.casefold())
        out.append(full)
    return out


# --- what goes in ----------------------------------------------------------------------------------------------------

@dataclass
class Entry:
    name: str
    path: str
    size: int
    mtime: float
    comic_id: int
    book_id: int = 0
    family: str = ""
    crc: int = field(default=0, repr=False)


# what ``plan`` reads of every book and its other files (whole rows of a large library are hundreds of MB)
_PLAN_COLS = (Comic.id, Comic.library_id, Comic.series_id, Comic.book_id, Comic.missing, Comic.trashed, Comic.format, Comic.file_role,
              Comic.path, Comic.file_name, Comic.file_ext, Comic.file_size, Comic.file_mtime, Comic.creators_json,
              Comic.series_name, Comic.title, Comic.number, Comic.book_type, Comic.quality_label, Comic.quality_owner,
              Comic.version_default)


def _alive(c: Comic) -> bool:
    return not c.missing and not c.trashed and c.format != FMT_ATTACHMENT and c.file_role != ROLE_ATTACHMENT


def _books_libraries(db: Session) -> list[int]:
    return list(db.scalars(select(Library.id).where(Library.kind == KIND_BOOK, Library.is_dump.is_(False),
                                                     Library.enabled.is_(True))))


def pick_file(book: Comic, formats: list[Comic], chosen: dict[str, int] | None = None, *,
              only_epub: bool = False) -> Comic | None:
    """The one file of a book that goes into the ZIP: the first family of ``FAMILY_ORDER`` the book has, of it the
    user's chosen version (``chosen``: family -> comic id) or else the default version. None: no such file."""
    from .book_versions import by_family, default_of

    files = [c for c in [book, *formats] if _alive(c)]
    families = by_family(files)
    for fam in EPUB_ONLY if only_epub else FAMILY_ORDER:
        versions = families.get(fam)
        if not versions:
            continue
        hit = next((c for c in versions if c.id == (chosen or {}).get(fam)), None)
        return hit or default_of(versions, book.id)
    return None


def plan(db: Session, user: User | None = None, *, lang: str | None = None,
         library_ids: list[int] | None = None, check_files: bool = True,
         only_epub: bool = False) -> tuple[list[Entry], dict]:
    """The files of the ZIP in their order, and counts {books, skipped_no_epub, skipped_missing_file, bytes}.
    ``check_files`` False: sizes from the database, no disk access (the summary the button shows)."""
    from .book_cycles import stand_in
    from .book_folders import UNKNOWN_AUTHOR, first_author, linked_authors

    ids = library_ids if library_ids is not None else _books_libraries(db)
    stats = {"books": 0, "skipped_no_epub": 0, "skipped_missing_file": 0, "bytes": 0}
    if not ids:
        return [], stats
    rows = list(db.scalars(select(Comic).where(Comic.library_id.in_(ids), Comic.missing.is_(False),
                                               Comic.trashed.is_(False))
                           .options(load_only(*_PLAN_COLS), lazyload(Comic.tags), lazyload(Comic.library),
                                    selectinload(Comic.series))))
    linked = linked_authors(db)
    formats: dict[int, list[Comic]] = {}
    books = []
    for c in rows:
        if c.book_id is None:
            if _alive(c):
                books.append(c)
        elif c.file_role == ROLE_FORMAT:
            formats.setdefault(c.book_id, []).append(c)
    chosen: dict[int, dict[str, int]] = {}
    if user is not None:
        for book_id, fam, comic_id in db.execute(select(BookVersionChoice.book_id, BookVersionChoice.family,
                                                        BookVersionChoice.comic_id)
                                                 .where(BookVersionChoice.user_id == user.id)):
            chosen.setdefault(book_id, {})[fam] = comic_id

    picked: list[tuple[str, Comic, Comic]] = []
    for book in books:
        f = pick_file(book, sorted(formats.get(book.id, []), key=lambda c: c.id), chosen.get(book.id),
                      only_epub=only_epub)
        if f is None:
            stats["skipped_no_epub"] += 1
            continue
        author = first_author(db, book, linked=linked)
        cycle = book.series.name if book.series is not None else book.series_name
        title = (book.title or "").strip() or (book.series_name if stand_in(book.series_name, book.title) else "") \
            or os.path.splitext(book.file_name)[0]
        name = arc_name(book_type=book.book_type, author=None if author == UNKNOWN_AUTHOR else author, cycle=cycle,
                        number=book.number, title=title, ext=f.file_ext or os.path.splitext(f.file_name)[1], lang=lang)
        picked.append((name, book, f))

    picked.sort(key=lambda p: (p[0].casefold(), p[2].id))
    entries = []
    for name, (_, book, f) in zip(unique_names([p[0] for p in picked]), picked):
        size, mtime = f.file_size or 0, f.file_mtime or 0
        if check_files:
            try:
                st = os.stat(f.path)
            except OSError as exc:
                log.warning("Book export: %s left out, the file is not there (%s)", f.path, exc)
                stats["skipped_missing_file"] += 1
                continue
            size, mtime = st.st_size, st.st_mtime
        entries.append(Entry(name=name, path=f.path, size=size, mtime=mtime, comic_id=f.id, book_id=book.id,
                             family=_family(f)))
        stats["books"] += 1
        stats["bytes"] += size
    return entries, stats


def _family(c: Comic) -> str:
    from .book_versions import family

    return family(c)


# --- the ZIP ---------------------------------------------------------------------------------------------------------

_MAX32 = 0xFFFFFFFF
_MAX16 = 0xFFFF
_LIMIT = _MAX32  # from this size / offset on a ZIP64 record (tests lower it to check the ZIP64 layout on small files)
_COUNT_LIMIT = _MAX16
_FLAGS = 0x0008 | 0x0800  # sizes and CRC in a data descriptor; names in UTF-8
_UNIX = 3 << 8
_FILE_MODE = (0o100644 << 16)


def _dos_time(mtime: float) -> tuple[int, int]:
    t = time.localtime(mtime or 0)
    if t.tm_year < 1980:
        return 0, (0 << 9) | (1 << 5) | 1  # 1980-01-01, the earliest a ZIP can say
    if t.tm_year > 2107:
        t = time.localtime(time.mktime((2107, 12, 31, 23, 59, 58, 0, 0, -1)))
    return ((t.tm_hour << 11) | (t.tm_min << 5) | (t.tm_sec // 2),
            ((t.tm_year - 1980) << 9) | (t.tm_mon << 5) | t.tm_mday)


class ZipStream:
    """A streamed ZIP of ``entries`` (stored, data descriptors, ZIP64 where needed). ``length`` is the exact number of
    bytes ``__iter__`` yields when every file still has its planned size."""

    def __init__(self, entries: list[Entry], chunk: int = CHUNK):
        self.entries = entries
        self.chunk = chunk
        self._names = [e.name.encode("utf-8") for e in entries]

    # headers (their lengths never depend on the CRC, so ``length`` can build them with CRC 0)
    @staticmethod
    def _big(e: Entry) -> bool:
        return e.size >= _LIMIT

    def _local(self, i: int) -> bytes:
        e, name = self.entries[i], self._names[i]
        tm, dt = _dos_time(e.mtime)
        big = self._big(e)
        extra = struct.pack("<HHQQ", 0x0001, 16, 0, 0) if big else b""
        return struct.pack("<IHHHHHIIIHH", 0x04034B50, 45 if big else 20, _FLAGS, 0, tm, dt, 0,
                           _MAX32 if big else 0, _MAX32 if big else 0, len(name), len(extra)) + name + extra

    def _descriptor(self, e: Entry) -> bytes:
        if self._big(e):
            return struct.pack("<IIQQ", 0x08074B50, e.crc, e.size, e.size)
        return struct.pack("<IIII", 0x08074B50, e.crc, e.size, e.size)

    def _central(self, i: int, offset: int) -> bytes:
        e, name = self.entries[i], self._names[i]
        tm, dt = _dos_time(e.mtime)
        big, far = self._big(e), offset >= _LIMIT
        fields = ([e.size, e.size] if big else []) + ([offset] if far else [])
        extra = struct.pack("<HH", 0x0001, 8 * len(fields)) + struct.pack(f"<{len(fields)}Q", *fields) if fields else b""
        version = 45 if fields else 20
        return struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, _UNIX | version, version, _FLAGS, 0, tm, dt, e.crc,
                           _MAX32 if big else e.size, _MAX32 if big else e.size, len(name), len(extra), 0, 0, 0,
                           _FILE_MODE, _MAX32 if far else offset) + name + extra

    def _end(self, count: int, cd_offset: int, cd_size: int) -> bytes:
        out = b""
        if count >= _COUNT_LIMIT or cd_offset >= _LIMIT or cd_size >= _LIMIT:
            z64 = cd_offset + cd_size
            out += struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, _UNIX | 45, 45, 0, 0, count, count, cd_size, cd_offset)
            out += struct.pack("<IIQI", 0x07064B50, 0, z64, 1)
            return out + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, min(count, _MAX16), min(count, _MAX16),
                                     min(cd_size, _MAX32), _MAX32, 0)
        return out + struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, count, count, cd_size, cd_offset, 0)

    @property
    def length(self) -> int:
        offset, offsets = 0, []
        for i, e in enumerate(self.entries):
            offsets.append(offset)
            offset += len(self._local(i)) + e.size + len(self._descriptor(e))
        cd_size = sum(len(self._central(i, o)) for i, o in enumerate(offsets))
        return offset + cd_size + len(self._end(len(self.entries), offset, cd_size))

    def _file(self, e: Entry) -> Iterator[bytes]:
        from .. import iostats

        try:
            f = open(e.path, "rb")
        except OSError as exc:
            log.warning("Book export stopped: %s is gone (%s)", e.path, exc)
            raise RuntimeError(NOT_IN_PLAN) from exc
        with f:
            if os.fstat(f.fileno()).st_size != e.size:
                log.warning("Book export stopped: %s changed its size since the download began", e.path)
                raise RuntimeError(NOT_IN_PLAN)
            iostats.record("file_read")
            crc, left = 0, e.size
            while left:
                data = f.read(min(self.chunk, left))
                if not data:
                    log.warning("Book export stopped: %s became shorter while it was read", e.path)
                    raise RuntimeError(NOT_IN_PLAN)
                crc = zlib.crc32(data, crc)
                left -= len(data)
                yield data
            e.crc = crc

    def __iter__(self) -> Iterator[bytes]:
        offset, offsets = 0, []
        for i, e in enumerate(self.entries):
            offsets.append(offset)
            head = self._local(i)
            yield head
            yield from self._file(e)
            tail = self._descriptor(e)
            yield tail
            offset += len(head) + e.size + len(tail)
        central = b"".join(self._central(i, o) for i, o in enumerate(offsets))
        yield central
        yield self._end(len(self.entries), offset, len(central))
