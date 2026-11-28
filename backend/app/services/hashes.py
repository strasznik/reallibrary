"""What a comic's file is, beyond its current bytes: the "same pages" fingerprint and the hashes it had before.

Two copies of one comic stop being byte-identical as soon as one of them gets a new ComicInfo.xml (the Dump
"write metadata" checkbox, ``write_comicinfo``), is converted to CBZ or replaced. The SHA-256 gate alone then
lets the same comic in a second time. Two more signals catch it:

* **content hash** (``Comic.content_hash``): SHA-256 over the uncompressed size and CRC-32 of every page image,
  in reading order, as the archive's own directory lists them (ZIP central directory, RAR headers, 7z header).
  Nothing is decompressed and only the directory is read, so it is cheap even on the HDD. Metadata members
  (ComicInfo.xml, ComicInfo.original.xml, sidecars, text files) do not count; page names do not count either,
  so a repack that renamed the pages but kept them byte for byte still matches. CBR -> CBZ conversion copies
  the pages 1:1, so the CBZ has the same content hash as the CBR it came from. Formats without per-member
  CRCs (CBT, PDF), e-books and book attachments get "" (no content hash), as do RAR5 archives that store
  BLAKE2 instead of CRC-32.
* **hash history** (``comic_hashes``): every SHA-256 (and content hash) the comic's file had before a change
  the app made or saw: the Dump file as it was imported, the file before the first ComicInfo.xml write, before
  a conversion, a replaced version. A Dump file whose SHA-256 is one of them is "the same original file".
"""

import hashlib
import json
import logging
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from ..models import Comic, ComicHash, Library, TrashItem
from . import images

log = logging.getLogger(__name__)

NO_CONTENT = ""  # content_hash for files that have none (None = not computed yet)
_PAGES_SALT = b"reallibrary-pages-1\n"  # bump the suffix if the definition ever changes
_EXTRAS_LIMIT = 40
_JUNK = (".ds_store", "thumbs.db", "desktop.ini")
APP_TAGS = (b"Tagged with RealLibrary", b"Tagged with RealComics")  # ComicInfo.xml written by this app (any name)

SHA256 = "sha256"
PAGES = "pages"


def _junk(name: str) -> bool:
    norm = name.replace("\\", "/")
    return "__MACOSX/" in norm or norm.rsplit("/", 1)[-1].lower() in _JUNK


def fingerprint(container, page_names: list[str] | None = None) -> tuple[str, dict[str, str]]:
    """(content hash, other members) of an open archive: ("", {}) when the format keeps no CRCs or a page has
    none. ``page_names``: the reading order when the caller has it already."""
    sums = container.member_checksums()
    if not sums:
        return NO_CONTENT, {}
    names = page_names if page_names is not None else container.page_names()
    if not names or any(n not in sums for n in names):
        return NO_CONTENT, {}
    h = hashlib.sha256(_PAGES_SALT)
    for name in names:
        size, crc = sums[name]
        h.update(f"{size}:{crc & 0xFFFFFFFF:08x}\n".encode())
    pages = set(names)
    extras = {n: f"{size}:{crc & 0xFFFFFFFF:08x}" for n, (size, crc) in sorted(sums.items())
              if n not in pages and not _junk(n)}
    if len(extras) > _EXTRAS_LIMIT:
        extras = dict(list(extras.items())[:_EXTRAS_LIMIT])
    return h.hexdigest(), extras


def set_content(comic: Comic, container, page_names: list[str] | None = None) -> None:
    """Stores the content hash of an archive the caller already opened (no extra disk access)."""
    if not applies(comic):
        clear_content(comic)
        return
    try:
        digest, extras = fingerprint(container, page_names)
    except Exception as exc:  # noqa: BLE001 - a fingerprint must never break a scan or a rewrite
        log.debug("No content hash for %s: %s", comic.path, exc)
        digest, extras = NO_CONTENT, {}
    comic.content_hash = digest
    comic.content_extras_json = json.dumps(extras, ensure_ascii=False) if digest else None


def clear_content(comic: Comic) -> None:
    comic.content_hash = NO_CONTENT
    comic.content_extras_json = None


def applies(comic: Comic) -> bool:
    """Only comic archives have pages to compare: not e-books, not a book's attachments."""
    from .comicinfo_writer import is_comic_archive

    return is_comic_archive(comic)


def compute_content(comic: Comic) -> bool:
    """Reads the archive's directory and stores the content hash. Returns True when the file was opened."""
    from .archive import open_container, detect_kind

    if comic.error or not applies(comic):
        clear_content(comic)
        return False
    path = Path(comic.path)
    if detect_kind(path) not in ("zip", "rar", "7z"):  # CBT and PDF keep no CRCs: reading them is a full read
        clear_content(comic)
        return False
    with open_container(path) as container:
        set_content(comic, container)
    return True


def read_content(comic: Comic) -> tuple[str, dict[str, str], bool]:
    """(content hash, extras, file opened) of the comic's archive, storing nothing: the slow part of
    compute_content for a caller that writes later (jobs.content_hashes on a Dump comic, outside DUMP_LOCK).
    Raises when the archive cannot be opened."""
    from .archive import open_container, detect_kind

    if comic.error or comic.trashed or not applies(comic):
        return NO_CONTENT, {}, False
    path = Path(comic.path)
    if detect_kind(path) not in ("zip", "rar", "7z"):
        return NO_CONTENT, {}, False
    with open_container(path) as container:
        try:
            digest, extras = fingerprint(container)
        except Exception as exc:  # noqa: BLE001 - as set_content: a fingerprint never breaks the caller
            log.debug("No content hash for %s: %s", comic.path, exc)
            digest, extras = NO_CONTENT, {}
    return digest, extras, True


def store_content(comic: Comic, digest: str, extras: dict[str, str]) -> None:
    comic.content_hash = digest
    comic.content_extras_json = json.dumps(extras, ensure_ascii=False) if digest else None


def ensure_content(comic: Comic) -> None:
    """The content hash, computed once (Dump analysis, the gate)."""
    if comic.content_hash is None:
        try:
            compute_content(comic)
        except Exception as exc:  # noqa: BLE001 - a broken archive simply has no content hash
            log.debug("No content hash for %s: %s", comic.path, exc)
            clear_content(comic)


def remember(db: Session, comic_id: int | None, kind: str, value: str | None, origin: str) -> bool:
    """Adds a hash to a comic's history (once). Returns True when a row was added."""
    if not comic_id or not value:
        return False
    with db.no_autoflush:
        if db.scalar(select(ComicHash.id).where(ComicHash.comic_id == comic_id, ComicHash.kind == kind,
                                                ComicHash.hash == value).limit(1)) is not None:
            return False
    pending = [o for o in db.new if isinstance(o, ComicHash) and (o.comic_id, o.kind, o.hash) == (comic_id, kind, value)]
    if pending:
        return False
    db.add(ComicHash(comic_id=comic_id, kind=kind, hash=value, origin=origin))
    return True


def has_history(db: Session, comic_id: int, kind: str = SHA256) -> bool:
    with db.no_autoflush:
        if db.scalar(select(ComicHash.id).where(ComicHash.comic_id == comic_id, ComicHash.kind == kind)
                     .limit(1)) is not None:
            return True
    return any(isinstance(o, ComicHash) and o.comic_id == comic_id and o.kind == kind for o in db.new)


def original_sha256(db: Session, comic: Comic) -> str | None:
    """The SHA-256 of the file as it entered the library (the oldest one known), or None."""
    return db.scalar(select(ComicHash.hash).where(ComicHash.comic_id == comic.id, ComicHash.kind == SHA256)
                     .order_by(ComicHash.id).limit(1))


def remember_current(db: Session, comic: Comic, origin: str) -> None:
    """Records the hashes of the comic's current file (those already known; nothing is read)."""
    remember(db, comic.id, SHA256, comic.full_hash, origin)
    remember(db, comic.id, PAGES, comic.content_hash, origin)


def before_rewrite(comic: Comic, origin: str, *, first_version: bool = True) -> None:
    """Called right before the app changes a library file's bytes (ComicInfo.xml write, conversion, replace):
    the hashes of the version about to go are kept. When the comic has no SHA-256 history yet and
    ``first_version`` says the file is still the one that entered the library, its SHA-256 is computed first
    (one sequential read of a file the rewrite reads in full anyway)."""
    db = object_session(comic)
    if db is None or comic.id is None:
        return
    if not comic.full_hash and first_version and not has_history(db, comic.id):
        try:
            comic.full_hash = images.full_hash(Path(comic.path))
        except OSError as exc:
            log.warning("Cannot hash %s before rewriting it: %s", comic.path, exc)
    remember_current(db, comic, origin)


def app_wrote(names: list[str], read_member) -> bool:
    """Whether the archive was rewritten by this app (any version): a ComicInfo.original.xml kept by the first
    write, or a ComicInfo.xml tagged by the app. ``read_member(name)`` reads one member."""
    info_name = None
    for name in names:
        base = name.replace("\\", "/").rsplit("/", 1)[-1].lower()
        if base == "comicinfo.original.xml":
            return True
        if base == "comicinfo.xml":
            info_name = name
    if info_name is None:
        return False
    try:
        xml = read_member(info_name)
    except Exception:  # noqa: BLE001 - unreadable: do not claim the file is the original
        return True
    return any(tag in xml for tag in APP_TAGS)


def replaced_stems(db: Session) -> set[tuple[str, str]]:
    """(folder, name stem) of library files that replaced or converted an older file still in the trash
    records: their current bytes are not the ones that entered the library."""
    out = set()
    for path in db.scalars(select(TrashItem.original_path).where(TrashItem.reason.in_(("converted", "replaced")))):
        p = Path(path)
        out.add((str(p.parent), p.stem))
    return out


def backfill(db: Session, comic: Comic, replaced: set[tuple[str, str]]) -> bool:
    """Upgrade pass for a comic imported by an older version: its content hash from the archive's directory,
    and its current SHA-256 (when already known) as the original one if the file was provably never rewritten
    (no app-written ComicInfo.xml, not a replace or conversion). Returns True when the file was opened."""
    from .archive import open_container, detect_kind

    opened = False
    untouched = (comic.full_hash is not None and not comic.library.is_dump  # a Dump file gets "import" when accepted
                 and (str(Path(comic.path).parent), Path(comic.path).stem) not in replaced)
    if comic.error or comic.trashed or not applies(comic):
        clear_content(comic)
    else:
        path = Path(comic.path)
        kind = detect_kind(path)
        if kind not in ("zip", "rar", "7z"):
            clear_content(comic)
        else:
            with open_container(path) as container:
                opened = True
                set_content(comic, container)
                if untouched and kind == "zip":  # only CBZ files are ever rewritten by the app
                    untouched = not app_wrote(container.all_names(), container.read)
    if untouched and not has_history(db, comic.id):
        remember(db, comic.id, SHA256, comic.full_hash, "backfill")
        if comic.content_hash:
            remember(db, comic.id, PAGES, comic.content_hash, "backfill")
    return opened


def backfill_query():
    """Comics whose content hash was never computed, in enabled libraries (the Dump included)."""
    return select(Comic.id).where(
        Comic.content_hash.is_(None), Comic.missing.is_(False),
        Comic.read_stamp.is_(None),  # 0.39: a file a reader failed on waits for its retry (services/unreadable.py)
        Comic.library_id.in_(select(Library.id).where(Library.enabled.is_(True))),
    )


# --- the Dump gate ----------------------------------------------------------------------------------------------

def _usable(comic: Comic, other: Comic | None) -> bool:
    return (other is not None and other.id != comic.id and not other.missing and other.library is not None
            and not other.library.is_dump)


def sha256_history_match(db: Session, comic: Comic) -> tuple[Comic, str] | None:
    """A library comic whose file once had this SHA-256 (and has other bytes now): (comic, origin)."""
    if not comic.full_hash:
        return None
    rows = db.execute(select(ComicHash.comic_id, ComicHash.origin).where(
        ComicHash.kind == SHA256, ComicHash.hash == comic.full_hash).order_by(ComicHash.id)).all()
    for comic_id, origin in rows:
        other = db.get(Comic, comic_id)
        if _usable(comic, other):
            return other, origin
    return None


def pages_match(db: Session, comic: Comic) -> tuple[Comic, str | None] | None:
    """A library comic with the same pages: now (origin None) or in an earlier version (its origin)."""
    if not comic.content_hash:
        return None
    for other in db.scalars(select(Comic).where(Comic.content_hash == comic.content_hash, Comic.id != comic.id,
                                                Comic.missing.is_(False)).order_by(Comic.id)):
        if _usable(comic, other):
            return other, None
    rows = db.execute(select(ComicHash.comic_id, ComicHash.origin).where(
        ComicHash.kind == PAGES, ComicHash.hash == comic.content_hash).order_by(ComicHash.id)).all()
    for comic_id, origin in rows:
        other = db.get(Comic, comic_id)
        if _usable(comic, other):
            return other, origin
    return None


def metadata_diff(a: Comic, b: Comic) -> dict[str, list[str]]:
    """Which non-page members differ between two archives with the same pages (from the stored listings)."""
    def load(c: Comic) -> dict[str, str]:
        try:
            return json.loads(c.content_extras_json or "{}") or {}
        except ValueError:
            return {}

    mine, theirs = load(a), load(b)
    return {
        "changed": sorted(n for n in mine.keys() & theirs.keys() if mine[n] != theirs[n]),
        "only_here": sorted(mine.keys() - theirs.keys()),
        "only_library": sorted(theirs.keys() - mine.keys()),
    }
