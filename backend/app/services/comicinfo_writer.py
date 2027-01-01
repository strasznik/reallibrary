"""Writing ComicInfo.xml into CBZ archives (opt-in; the sidecar stays the default).

Rewriting an archive reads and writes the whole file, which is heavy on slow
hard drives — so it only happens on request or after edits/matches when the
``write_comicinfo`` setting is on, never during scans. Fields the app does not
manage (ScanInformation, AgeRating, LanguageISO, ...) are kept as they were, and a
ComicInfo.xml written by another tool survives the first rewrite as
``ComicInfo.original.xml`` next to ours (readers ignore it; nothing is lost for good).
"""

import json
import logging
import os
import shutil
import stat
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path

from .. import audit, iostats, locks
from ..config import APP_NAME, APP_VERSION
from ..models import FMT_ATTACHMENT, FMT_BOOK, KIND_ARTBOOK, KIND_BOOK, Comic, Library
from . import atomic, hashes, images, pages, previews, unreadable
from .archive import detect_kind, rmtree_quiet

log = logging.getLogger(__name__)

# ComicInfo v2.0/2.1 element order (readers with strict schemas care about it).
ORDER = [
    "Title", "Series", "Number", "Count", "Volume", "AlternateSeries", "AlternateNumber", "AlternateCount",
    "Summary", "Notes", "Year", "Month", "Day", "Writer", "Penciller", "Inker", "Colorist", "Letterer",
    "CoverArtist", "Editor", "Translator", "Publisher", "Imprint", "Genre", "Tags", "Web", "PageCount",
    "LanguageISO", "Format", "BlackAndWhite", "Manga", "Characters", "Teams", "Locations", "ScanInformation",
    "StoryArc", "StoryArcNumber", "SeriesGroup", "AgeRating", "Pages", "CommunityRating",
    "MainCharacterOrTeam", "Review", "GTIN",
]
CREATORS = {"writer": "Writer", "author": "Writer", "penciller": "Penciller", "artist": "Penciller", "inker": "Inker",
            "colorist": "Colorist", "letterer": "Letterer", "cover": "CoverArtist", "editor": "Editor"}
TAGS = {"character": "Characters", "team": "Teams", "location": "Locations", "arc": "StoryArc",
        "genre": "Genre", "tag": "Tags", "concept": "Tags"}
FORMATS = {"tpb": "TPB", "omnibus": "Omnibus", "story_arc": "Story Arc", "one_shot": "One-Shot", "annual": "Annual", "artbook": "Artbook", "manga": "Manga"}
MANAGED = {"Title", "Series", "Number", "Volume", "Summary", "Notes", "Year", "Month", "Publisher", "Web",
           "PageCount", "LanguageISO", "Format", "Manga", "Pages", *CREATORS.values(), *TAGS.values()}


# A foreign ComicInfo.xml is kept under this name inside the archive the first time we replace it.
ORIGINAL_NAME = "ComicInfo.original.xml"


class WriteError(Exception):
    pass


def _managed_values(comic: Comic) -> dict[str, str | None]:
    creators = json.loads(comic.creators_json or "{}")
    values: dict[str, str | None] = {
        "Title": comic.title,
        "Series": comic.series.name if comic.series else comic.series_name,
        "Number": comic.number,
        "Volume": str(comic.volume) if comic.volume else None,
        "Summary": comic.summary,
        "Year": str(comic.year) if comic.year else None,
        "Month": str(comic.month) if comic.month else None,
        "Publisher": comic.publisher_name,
        "Web": comic.cv_url,
        "PageCount": str(comic.page_count) if comic.page_count else None,
        "LanguageISO": comic.language,
        "Format": FORMATS.get(comic.format),
        "Manga": "YesAndRightToLeft" if comic.reading_direction == "rtl" else None,
        "Notes": f"Tagged with {APP_NAME} {APP_VERSION}"
                 + (f" [CVDB{comic.cv_issue_id}]" if comic.cv_issue_id else ""),
    }
    for role, element in CREATORS.items():
        if creators.get(role):
            merged = (values.get(element) or "").split(", ") if values.get(element) else []
            values[element] = ", ".join(dict.fromkeys(merged + creators[role]))
    for tag in sorted(comic.tags, key=lambda t: t.name.lower()):
        element = TAGS.get(tag.kind)
        if element:
            values[element] = ", ".join(filter(None, [values.get(element), tag.name]))
    return values


def _pages_element(comic: Comic, existing: ET.Element | None) -> ET.Element:
    """<Pages>: entries written by other tools (ComicTagger page types, bookmarks) are kept;
    only the FrontCover marker is ours and follows the cover chosen in the app."""
    pages = existing if existing is not None else ET.Element("Pages")
    cover = str(comic.cover_page)
    found = False
    for page in pages.findall("Page"):
        if page.get("Image") == cover:
            page.set("Type", "FrontCover")
            found = True
        elif page.get("Type") == "FrontCover":
            del page.attrib["Type"]
    if not found:
        ET.SubElement(pages, "Page", {"Image": cover, "Type": "FrontCover"})
        pages[:] = sorted(pages, key=lambda p: int(p.get("Image", "0")) if p.get("Image", "0").isdecimal() else 0)
    return pages


def build_comicinfo(comic: Comic, existing: bytes | None) -> bytes:
    kept: dict[str, ET.Element] = {}
    existing_pages: ET.Element | None = None
    if existing:
        try:
            for el in ET.fromstring(existing):
                if el.tag == "Pages":
                    existing_pages = el
                elif el.tag not in MANAGED:
                    kept[el.tag] = el
        except ET.ParseError:
            pass
    root = ET.Element("ComicInfo", {
        "xmlns:xsd": "http://www.w3.org/2001/XMLSchema",
        "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
    })
    values = _managed_values(comic)
    for tag in ORDER + [t for t in kept if t not in ORDER]:
        if tag == "Pages":
            root.append(_pages_element(comic, existing_pages))
        elif tag in kept:
            root.append(kept[tag])
        elif values.get(tag):
            ET.SubElement(root, tag).text = values[tag]
    ET.indent(root, "  ")
    return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="utf-8")


def _existing(zf: zipfile.ZipFile) -> tuple[str | None, bytes | None]:
    for info in zf.infolist():
        if info.filename.replace("\\", "/").rsplit("/", 1)[-1].lower() == "comicinfo.xml":
            return info.filename, zf.read(info)
    return None, None


def _basename(member: str) -> str:
    return member.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _has_original(zf: zipfile.ZipFile) -> bool:
    return any(_basename(info.filename) == ORIGINAL_NAME.lower() for info in zf.infolist())


def _ours(xml: bytes) -> bool:
    # RealComics is the app's name up to 0.03: its ComicInfo.xml is ours too, not another tool's original
    return any(tag in xml for tag in hashes.APP_TAGS)


def is_comic_archive(comic: Comic) -> bool:
    """False for e-books and the files that go with them (an extras ZIP or RAR in a Books library): they are
    never rewritten (ComicInfo.xml) nor converted to CBZ, whatever their file type. 0.51: a book in a comic archive
    (CBZ/CBR/CB7/CBT, ``books.BOOK_ARCHIVE_EXTS``) follows the artbook rule: a comic archive (opt-in ComicInfo.xml,
    CBR -> CBZ on request)."""
    from .books import BOOK_ARCHIVE_EXTS

    library = comic.library
    if comic.format == FMT_ATTACHMENT:
        return False
    if comic.file_ext in BOOK_ARCHIVE_EXTS:
        return True
    if comic.format == FMT_BOOK and not (library is not None and library.kind == KIND_ARTBOOK):
        return False  # an artbook's format is "book" since 0.28: its CBZ is still a comic archive
    return library is None or library.kind != KIND_BOOK


def comic_archive_clause():
    """``is_comic_archive`` as a query condition (lists and jobs that select by file type)."""
    from sqlalchemy import select

    from sqlalchemy import or_

    from .books import BOOK_ARCHIVE_EXTS

    artbooks = select(Library.id).where(Library.kind == KIND_ARTBOOK)
    archive_book = Comic.file_ext.in_(sorted(BOOK_ARCHIVE_EXTS))  # 0.51: a CBZ book follows the artbook rule
    return (Comic.format != FMT_ATTACHMENT) & or_(archive_book, or_(Comic.format != FMT_BOOK,
                                                                     Comic.library_id.in_(artbooks))
                                                  & Comic.library_id.not_in(select(Library.id)
                                                                            .where(Library.kind == KIND_BOOK)))


def supported(comic: Comic) -> bool:
    if not is_comic_archive(comic):  # an EPUB or a book's extras ZIP is not a comic archive
        return False
    try:
        return detect_kind(Path(comic.path)) == "zip"
    except OSError:
        return False


def _keep_owner_and_mode(path: Path, before: os.stat_result) -> None:
    """The rewritten (or converted) archive is a new file: it gets the owner, group and permissions of the one it replaces (other apps
    and users of the share keep their access). Best effort: a share may refuse either."""
    for uid in (before.st_uid, -1):  # only root may give a file away; its group often can be set
        try:
            os.chown(path, uid, before.st_gid)
            break
        except OSError:
            continue
    try:
        os.chmod(path, stat.S_IMODE(before.st_mode))
    except OSError as exc:
        log.debug("Permissions of %s not kept: %s", path, exc)


def write_into_cbz(comic: Comic) -> str:
    """Returns "written", "unchanged" or "unsupported". Updates the comic's file
    fingerprint so the next scan does not treat the file as changed."""
    path = Path(comic.path)
    from .write_guard import note_blocked, writes_allowed

    if not writes_allowed(path):  # an in-place library: archives are never rewritten (the database keeps the data)
        note_blocked(path, "write ComicInfo.xml into an archive")
        return "unsupported"
    if comic.library.is_dump or not path.exists() or not supported(comic):
        return "unsupported"
    with zipfile.ZipFile(path) as zf:
        old_name, old_xml = _existing(zf)
        has_original = _has_original(zf)
        # Another tool's ComicInfo.xml is kept once, under a different name; ours is not worth it.
        keep_original = old_xml is not None and not _ours(old_xml) and not has_original
    new_xml = build_comicinfo(comic, old_xml)
    if old_xml is not None and old_xml.strip() == new_xml.strip():
        return "unchanged"
    before = path.stat()
    if shutil.disk_usage(path.parent).free < before.st_size * 1.1:
        raise WriteError("Not enough free space next to the file to rewrite it")
    # the bytes as they are now stay recognisable (a copy of this file arriving in Dump later); hashed in full
    # only when this is still the file that entered the library (never rewritten by the app)
    hashes.before_rewrite(comic, "before_write",
                          first_version=not has_original and not (old_xml is not None and _ours(old_xml)))

    tmp = path.with_name(f".{path.name}.rc-tmp")
    try:
        with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", allowZip64=True) as dst:
            for info in src.infolist():
                if info.filename == old_name:
                    continue
                copy = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                copy.compress_type = info.compress_type
                copy.external_attr = info.external_attr
                copy.comment = info.comment
                with src.open(info) as fsrc, dst.open(copy, "w", force_zip64=info.file_size > 2**31) as fdst:
                    shutil.copyfileobj(fsrc, fdst, 1024 * 1024)
            stamp = datetime.now().timetuple()[:6]
            if keep_original:
                dst.writestr(zipfile.ZipInfo(ORIGINAL_NAME, date_time=stamp), old_xml,
                             compress_type=zipfile.ZIP_DEFLATED)
            dst.writestr(zipfile.ZipInfo("ComicInfo.xml", date_time=stamp), new_xml,
                         compress_type=zipfile.ZIP_DEFLATED)
            dst.comment = src.comment
        _keep_owner_and_mode(tmp, before)
        # the new archive is on the disk before it takes the name: a power cut after the rename must not leave a
        # file whose name points at blocks never written (the original is gone by then)
        atomic.fsync_file(tmp)
        # a long rewrite (minutes for an omnibus): the comic may have moved, gone to the trash or changed meanwhile;
        # checked under DUMP_LOCK (moves to another library, tidying, scans and replaces hold it) right before the
        # swap, else the rewrite is dropped and the file stays as it is
        with locks.background_hold():
            if not still_same(comic, path, before):
                raise WriteError(CHANGED_MEANWHILE)
            os.replace(tmp, path)
            atomic.fsync_dir(path.parent)
        iostats.record("archive_write")
        # 0.46: a rewrite of the user's file is logged like a move (same place, new bytes)
        audit.record("comicinfo write", comic.id, path.name, path, path, size=before.st_size,
                     kept_original=keep_original)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    st = path.stat()
    pages.retag_caches(comic.id, comic.file_mtime, st.st_mtime, comic.cover_page)
    previews.retag(comic, comic.file_mtime, st.st_mtime)
    unreadable.same_pages(comic, st.st_size, st.st_mtime)
    comic.file_size = st.st_size
    comic.file_mtime = st.st_mtime
    comic.quick_hash = images.quick_hash(path)
    comic.full_hash = comic.ko_hash = None
    try:  # the pages were copied 1:1, but the listing of metadata members changed: the new directory (just written)
        hashes.compute_content(comic)
    except Exception:  # noqa: BLE001 - computed again by the content_hashes job
        comic.content_hash = None
    return "written"


CHANGED_MEANWHILE = "The file was moved, trashed or changed during the rewrite; nothing was written"


def still_same(comic: Comic, path: Path, before: os.stat_result) -> bool:
    """The comic's row (as committed, read in a session of its own: a move, the trash or a rescan meanwhile are
    committed by other threads) still points at ``path``, is neither trashed nor missing, and the file has the
    size and mtime it had when the rewrite started. A row not committed yet is known to this session only: its
    own values count."""
    from ..db import session_scope

    with session_scope() as other:
        row = other.get(Comic, comic.id)
        state = (row.path, row.trashed, row.missing) if row is not None else (comic.path, comic.trashed, comic.missing)
    if state[0] != str(path) or state[1] or state[2]:
        return False
    try:
        now = path.stat()
    except OSError:
        return False
    return now.st_size == before.st_size and now.st_mtime_ns == before.st_mtime_ns


def verify_conversion(target: Path, work: Path, original_pages: list[str], files: dict[str, Path] | None = None) -> None:
    """Checks a freshly written CBZ against what was extracted from the original (to ``work``; ``files``: each member's
    file there), before the original goes to the trash: the archive opens and its checksums match, it has the same
    pages in the same order, every page has the same size in bytes, and every image decodes. Raises WriteError
    otherwise."""
    from .archive import open_container

    try:
        with zipfile.ZipFile(target) as zf:
            broken = zf.testzip()  # CRC of every member
            if broken is not None:
                raise WriteError(f"Verification failed: {broken} is damaged in the new CBZ; the original is kept")
            infos = {i.filename: i for i in zf.infolist()}
            for name in original_pages:
                info = infos.get(name)
                if info is None:
                    raise WriteError(f"Verification failed: page {name} is missing from the new CBZ; "
                                     "the original is kept")
                if info.file_size != (files[name] if files else work / name).stat().st_size:
                    raise WriteError(f"Verification failed: page {name} differs in size; the original is kept")
                try:
                    with zf.open(info) as fh:
                        img = images.open_image(fh.read())
                        img.verify()
                except WriteError:
                    raise
                except Exception as exc:  # noqa: BLE001 - any decoding problem means "do not trust the copy"
                    raise WriteError(f"Verification failed: page {name} cannot be decoded ({exc}); "
                                     "the original is kept") from None
        with open_container(target) as check:
            pages = check.page_names()
    except zipfile.BadZipFile as exc:
        raise WriteError(f"Verification failed: the new CBZ does not open ({exc}); the original is kept") from None
    if pages != list(original_pages):
        raise WriteError(f"Verification failed: {len(pages)} pages instead of {len(original_pages)}; "
                         "the original is kept")


def _unpack_apart(container, work: Path, names: list[str]) -> dict[str, Path]:
    """Unpacks the members; {name: its file}. Names that differ only in case ("01.jpg", "01.JPG") are one file on a disk
    that does not tell them apart, and the second would take the place of the first: each goes to a folder of its own."""
    import unicodedata
    import zlib

    def folded(name: str) -> str:
        return unicodedata.normalize("NFC", name.replace("\\", "/")).casefold()

    seen: dict[str, int] = {}
    layers: list[list[str]] = []
    for name in names:
        n = seen[folded(name)] = seen.get(folded(name), -1) + 1
        if n == len(layers):
            layers.append([])
        layers[n].append(name)
    if len(layers) < 2:
        container.extract_pages(work, names)
        return {name: work / name for name in names}
    files = {}
    for n, layer in enumerate(layers):
        folder = work / str(n)
        container.extract_pages(folder, layer)
        files |= {name: folder / name for name in layer}
    # a tool may itself take one of the names for the other: each file must hold what the archive has under its name
    sums = container.member_checksums() or {}
    for name in names:
        if not seen[folded(name)] or not files[name].is_file():
            continue
        data = files[name].read_bytes()
        if zlib.crc32(data) != sums[name][1] if name in sums else data != container.read(name):
            raise WriteError(f"{name}: another file of the archive has the same name but for upper and lower case, and "
                             "the two cannot be told apart; nothing was changed")
    return files


def convert_to_cbz(db, comic: Comic) -> Comic:
    """CBR/CB7/CBT -> CBZ: the images are copied 1:1 into a ZIP (RAR cannot be written
    without the proprietary rar tool). The original goes to the trash; the comic keeps
    its id, progress and metadata."""
    from .archive import _is_safe_member, open_container, rmtree_quiet, sort_pages
    from .replace import replace_file

    if not is_comic_archive(comic):
        raise WriteError("Only comic archives can be converted to CBZ (not e-books or their attachments)")
    path = Path(comic.path)
    from .write_guard import BLOCKED, note_blocked, writes_allowed

    if not writes_allowed(path):  # an in-place library: no conversion (it would replace the user's file)
        note_blocked(path, "convert an archive to CBZ")
        raise WriteError(BLOCKED)
    kind = detect_kind(path)
    if kind == "zip":
        return comic
    if kind not in ("rar", "7z", "tar"):
        raise WriteError("Only CBR, CB7 and CBT files can be converted to CBZ")
    before = path.stat()
    if shutil.disk_usage(path.parent).free < before.st_size * 2.3:
        raise WriteError("Not enough free space next to the file to convert it")
    from .replace import ChangedMeanwhile, file_state

    started = file_state(comic)  # 0.45: the swap happens only if this is still the file (and row) at the end
    work = path.parent / f".rc-convert-{comic.id}"
    target = path.parent / f".rc-convert-{comic.id}.cbz"
    rmtree_quiet(work)
    try:
        with open_container(path) as container:
            # skip directory entries; refuse absolute or ".."-traversing member names (zip-slip)
            names = [n for n in container.all_names() if n.replace("\\", "/").rsplit("/", 1)[-1] and _is_safe_member(n)]
            original_pages = container.page_names()
            files = _unpack_apart(container, work, names)
        iostats.record("archive_write")
        lost = [n for n in original_pages if n not in files or not files[n].is_file()]
        if lost:
            raise WriteError(f"{len(lost)} page(s) could not be read from the original (e.g. {lost[0]}); "
                             "nothing was changed")
        with zipfile.ZipFile(target, "w", allowZip64=True) as zf:
            for name in sort_pages(names):
                source = files[name]
                if not source.is_file():
                    continue
                stored = Path(name).suffix.lower() in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".jxl")
                zf.write(source, name, compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED)
        # The original is moved to the trash only if the copy is complete and readable.
        verify_conversion(target, work, original_pages, files)
        _keep_owner_and_mode(target, before)
        rmtree_quiet(work)
        try:
            return replace_file(db, comic, target, reason="converted", expected=started)
        except ChangedMeanwhile as exc:
            raise WriteError(str(exc)) from None
    finally:
        rmtree_quiet(work)
        target.unlink(missing_ok=True)


CONVERTIBLE = (".cbr", ".rar", ".cb7", ".7z", ".cbt", ".tar")
WRITABLE = (".cbz", ".zip") + CONVERTIBLE


def stale_temps(comic: Comic) -> list[Path]:
    """The working files a rewrite of ``comic`` leaves next to it when the app is stopped mid-write (a container
    restart kills the job thread: no cleanup runs). They hold a partial copy of the comic, gigabytes for an
    omnibus (they can take several GB next to a large omnibus)."""
    path = Path(comic.path)
    return [path.with_name(f".{path.name}.rc-tmp"), path.parent / f".rc-convert-{comic.id}",
            path.parent / f".rc-convert-{comic.id}.cbz"]


def clean_stale_temps(db, comic_ids: list[int] | None) -> int:
    """After a restart that interrupted a ComicInfo.xml write or a conversion: removes their working files for
    those comics (all archives when the job had no list). One stat per comic, no reading."""
    from sqlalchemy import select

    q = select(Comic).where(Comic.missing.is_(False), Comic.file_ext.in_(WRITABLE))
    if comic_ids:
        q = q.where(Comic.id.in_(comic_ids))
    removed = 0
    from .write_guard import writes_allowed

    for comic in db.scalars(q):
        if not writes_allowed(comic.path):  # nothing of the app's is ever made in an in-place library
            continue
        for p in stale_temps(comic):
            try:
                if p.is_dir():
                    rmtree_quiet(p)
                    removed += 1
                elif p.exists():
                    p.unlink()
                    removed += 1
            except OSError:
                continue
    if removed:
        log.info("Removed %d working file(s) left by an interrupted rewrite", removed)
    return removed

