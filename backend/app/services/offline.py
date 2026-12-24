"""Reading in the browser ("Download to browser"): the browser stores a ZIP of the comic and reads each page
straight out of it. The server only says where every page starts in that ZIP (a manifest).

* CBZ/ZIP files are sent as they are (one sequential read of the library file); the manifest comes from the
  ZIP's own directory (a few kilobytes read).
* CBR/CB7/CBT/PDF become a page bundle first: a stored (uncompressed) ZIP built from the reader cache, with
  progress, kept next to the extracted copy (it goes away with it). A PDF book (Books library) goes this way too:
  it opens in the page reader.
* An EPUB/KEPUB book is stored whole (the browser's EPUB reader opens the file itself): no manifest, no pages.
* Download-only e-books (MOBI, FB2, ...) and a book's attachments open in other apps: not offered.
"""

import json
import logging
import mimetypes
import os
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

from .. import iostats
from ..models import Comic
from . import pages
from .archive import DamagedPages, detect_kind
from .books import DOWNLOAD_ONLY_EXTS

log = logging.getLogger(__name__)

_BUILDS: dict[int, dict] = {}
_GUARD = threading.Lock()


def _mime(name: str) -> str:
    return mimetypes.guess_type(name)[0] or "image/jpeg"


def _manifest(zip_path: Path, names: list[str]) -> list[dict] | None:
    """Where each page's local header starts, its compressed size and method (0 stored, 8 deflate).
    None when a page is missing or uses a method browsers cannot unpack."""
    try:
        with zipfile.ZipFile(zip_path) as zf:
            out = []
            for name in names:
                info = zf.getinfo(name)
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or info.flag_bits & 0x1:
                    return None
                out.append({"offset": info.header_offset, "size": info.compress_size,
                            "method": info.compress_type, "type": _mime(name)})
            return out
    except (KeyError, OSError, zipfile.BadZipFile):
        return None


def bundle_path(comic: Comic) -> Path:
    return pages._cache_root("extract") / pages._comic_tag(comic) / "offline.zip"


def _snapshot(comic: Comic) -> SimpleNamespace:
    return SimpleNamespace(id=comic.id, path=comic.path, file_ext=comic.file_ext, file_mtime=comic.file_mtime,
                           page_count=comic.page_count, pages_json=comic.pages_json)


def _build(snapshot: SimpleNamespace, status: dict) -> None:
    target = bundle_path(snapshot)  # type: ignore[arg-type]
    tmp = target.with_name(pages.BUNDLE_IN_PROGRESS)
    try:
        # 1) extract (or copy the PDF) into the reader cache: one sequential read of the library file
        pages._ensure_local(snapshot, pages.page_names(snapshot), {"done": 0})  # type: ignore[arg-type]
        target.parent.mkdir(parents=True, exist_ok=True)
        # the .part file marks the copy as in use: other comics' extractions trim the cache around it
        tmp.touch()
        os.utime(target.parent)  # (and it is the most recently used folder)
        # 2) page bundle from the cache
        names = []
        with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
            for i in range(snapshot.page_count):
                try:
                    data, ext = pages.read_page(snapshot, i, pdf_width=2000)  # type: ignore[arg-type]
                except DamagedPages:  # an empty member: the reader says "This page is damaged" in its place
                    data, ext = b"", ""
                name = f"{i:04d}{ext or '.jpg'}"
                zf.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_STORED)
                names.append(name)
                status["done"] = i + 1
        manifest = _manifest(tmp, names)
        if manifest is None:
            raise RuntimeError("The page bundle could not be indexed")
        tmp.replace(target)
        target.with_suffix(".json").write_text(json.dumps(manifest))
        status.update(state="ready")
    except Exception as exc:  # noqa: BLE001 - reported to the browser
        log.warning("Offline bundle for comic %s failed: %s", snapshot.id, exc)
        tmp.unlink(missing_ok=True)
        status.update(state="error", error=str(exc)[:300])


WHOLE_FILE_EXTS = (".epub", ".kepub")


def mode(comic: Comic) -> str | None:
    """How the browser stores this item: "file" (an EPUB book, read by the EPUB reader), "pages" (comics, manga,
    PDFs: read page by page) or None (download-only e-books and attachments open in other apps)."""
    if comic.format == "attachment":
        return None
    if comic.format == "book":
        if comic.file_ext in WHOLE_FILE_EXTS:
            return "file"
        if comic.file_ext in DOWNLOAD_ONLY_EXTS:
            return None
    return "pages"


def info(comic: Comic) -> dict:
    """{"state": "ready", "source": "original"|"bundle", "size", "pages": [...]} or {"state": "preparing",
    "done", "total"} while a bundle is being built (call again to follow it). An EPUB book is ready at once:
    the whole file, no pages (one stat of the file; the download that follows reads it anyway)."""
    if mode(comic) == "file":
        return {"state": "ready", "source": "original", "size": Path(comic.path).stat().st_size, "pages": []}
    if comic.file_ext in (".cbz", ".zip"):
        iostats.record("archive_open")  # the library file: its first bytes, the ZIP directory and its size
        try:
            is_zip = detect_kind(Path(comic.path)) == "zip"
        except OSError:
            is_zip = False
        if is_zip:
            manifest = _manifest(Path(comic.path), pages.page_names(comic))
            if manifest is not None:
                return {"state": "ready", "source": "original", "size": Path(comic.path).stat().st_size,
                        "pages": manifest}
    target = bundle_path(comic)
    meta = target.with_suffix(".json")
    if target.exists() and meta.exists():
        with _GUARD:
            _BUILDS.pop(comic.id, None)  # finished and now reported: forget it
        return {"state": "ready", "source": "bundle", "size": target.stat().st_size, "pages": json.loads(meta.read_text())}
    with _GUARD:
        status = _BUILDS.get(comic.id)
        if status is not None and status["state"] == "error":  # reported once; the next call tries again
            _BUILDS.pop(comic.id)
            return {k: v for k, v in status.items() if k != "tag"}
        if status is None or status["state"] != "preparing" or status.get("tag") != pages._comic_tag(comic):
            status = {"state": "preparing", "done": 0, "total": comic.page_count, "tag": pages._comic_tag(comic)}
            _BUILDS[comic.id] = status
            threading.Thread(target=_build, args=(_snapshot(comic), status), name=f"offline-{comic.id}",
                             daemon=True).start()
    if status["state"] == "ready":  # finished between the checks above
        return info(comic)
    return {k: v for k, v in status.items() if k != "tag"}


def file_for(comic: Comic, source: str) -> Path:
    return Path(comic.path) if source == "original" else bundle_path(comic)
