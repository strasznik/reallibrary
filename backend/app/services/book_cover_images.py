"""The pictures an EPUB holds, to choose its cover from ("Change cover" on an e-book).

An EPUB has no page images: its "pages" are XHTML documents, so the page thumbnails a comic's cover dialog shows
cannot exist for it. What it does hold are pictures: the cover the package declares and the illustrations. This module
lists them (``epub_images``: the declared cover first, so index 0 is the cover the scan took) and reads one
(``epub_image``). The user's pick is kept as the book's ``cover_page`` = its index in this list, locked like a comic's
cover page; ``file_cover`` gives the cover a scan or a cover rebuild uses: the pick when there is one, else the file's
own. Reads the file only when asked (the dialog, a scan, a rebuild): never in a list or a page view."""

from __future__ import annotations

import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from . import book_xml
from .archive import MAX_PAGE_BYTES, ArchiveError, zip_read_capped

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp")
MAX_IMAGES = 60  # a picture book can hold hundreds; the dialog offers the first ones
MIN_BYTES = 3 * 1024  # smaller files are icons, ornaments and separators, never a cover
_NS = {"c": "urn:oasis:names:tc:opendocument:xmlns:container", "opf": "http://www.idpf.org/2007/opf"}


def is_epub(comic) -> bool:
    return str(getattr(comic, "path", "") or "").lower().endswith(".epub")


def _package(zf: zipfile.ZipFile, names: set[str]):
    """(the OPF root, its folder) or (None, None) when the package cannot be read."""
    try:
        container = book_xml.parse(zip_read_capped(zf, "META-INF/container.xml"))
        rootfile = container.find(".//c:rootfile", _NS)
        opf_path = rootfile.get("full-path") if rootfile is not None else None
        if not opf_path or opf_path not in names:
            return None, None
        return book_xml.parse(zip_read_capped(zf, opf_path)), PurePosixPath(opf_path).parent
    except (KeyError, ET.ParseError, ArchiveError):
        return None, None


def _ordered(zf: zipfile.ZipFile) -> list[str]:
    names = set(zf.namelist())
    opf, base = _package(zf, names)
    found: list[str] = []
    cover: list[str] = []
    if opf is not None:
        def href(item) -> str | None:
            h = item.get("href")
            if not h:
                return None
            full = str(PurePosixPath(str(base / h) if str(base) != "." else h))
            return full if full in names else (unquote(full) if unquote(full) in names else None)

        manifest = opf.findall("opf:manifest/opf:item", _NS)
        by_id = {i.get("id"): i for i in manifest}
        declared = None
        for m in opf.findall("opf:metadata/opf:meta", _NS):  # the same order of signals the scan uses (books.py)
            if (m.get("name") or "").lower() == "cover" and m.get("content") in by_id:
                declared = by_id[m.get("content")]
                break
        if declared is None:
            declared = next((i for i in manifest if "cover-image" in (i.get("properties") or "").split()), None)
        for item in manifest:
            if not (item.get("media-type") or "").startswith("image/"):
                continue
            full = href(item)
            if not full:
                continue
            if item is declared or (declared is None and "cover" in (item.get("id", "") + item.get("href", "")).lower()):
                cover.append(full)
            else:
                found.append(full)
    else:  # no readable package: the pictures in the archive's own order
        found = [n for n in zf.namelist() if n.lower().endswith(IMAGE_EXTS)]
    out: list[str] = []
    for name in cover[:1] + found:
        if name in out or not name.lower().endswith(IMAGE_EXTS):
            continue
        try:
            if zf.getinfo(name).file_size < MIN_BYTES and name not in cover:
                continue
        except KeyError:
            continue
        out.append(name)
        if len(out) >= MAX_IMAGES:
            break
    return out


def epub_images(path: str | Path) -> list[str]:
    """The pictures of an EPUB that may be its cover, the declared cover first. [] when the file cannot be read."""
    try:
        with zipfile.ZipFile(path) as zf:
            return _ordered(zf)
    except (zipfile.BadZipFile, OSError):
        return []


def epub_image(path: str | Path, index: int) -> bytes:
    """One picture of ``epub_images`` (IndexError: no such picture; OSError / ArchiveError: unreadable)."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = _ordered(zf)
            if not 0 <= index < len(names):
                raise IndexError(index)
            return zip_read_capped(zf, names[index], MAX_PAGE_BYTES)
    except zipfile.BadZipFile as exc:
        raise OSError(str(exc)) from exc


def chosen(comic) -> int | None:
    """The picture the user chose for this e-book (its index), or None (the file's own cover)."""
    from .library import locked_fields

    if is_epub(comic) and (comic.cover_page or 0) > 0 and "cover_page" in locked_fields(comic):
        return comic.cover_page
    return None


def file_cover(comic, own: bytes | None = None) -> bytes | None:
    """The cover a scan or a rebuild takes from the file: the user's picture when one was chosen and is still there,
    else ``own`` (the file's declared cover, when the caller read it already) or the file's own cover."""
    index = chosen(comic)
    if index is not None:
        try:
            return epub_image(comic.path, index)
        except (IndexError, OSError, ArchiveError):
            pass  # the file changed and the picture is gone: the file's own cover
    if own is not None:
        return own
    from .books import BookError, read_book

    try:
        return read_book(Path(comic.path)).cover
    except (BookError, OSError):
        return None
