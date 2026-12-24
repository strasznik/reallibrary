"""Page / cover image delivery with on-disk caches.

The library usually lives on NAS hard drives. When a comic is opened for
reading it is read from the library **once**, sequentially: archives are
extracted and PDFs copied into ``<data>/cache`` (ideally on an SSD). All page
requests are then served from the cache, so the HDDs can spin down while you
read. The cache is trimmed LRU-style to ``extract_cache_mb``.
"""

import json
import logging
import os
import re
import shutil
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pypdfium2 import PdfiumError

from .. import iostats
from ..config import get_config
from ..models import Comic
from . import atomic, images, unreadable
from .archive import ArchiveError, DamagedPages, MemberDamaged, PdfContainer, open_container, rmtree_quiet

log = logging.getLogger(__name__)

_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
_locks_guard = threading.Lock()
# One extraction at a time, whoever asks (two readers, OPDS, thumbnails): the HDDs are read
# sequentially instead of two archives being pulled from a NAS side by side.
_EXTRACT_GATE = threading.Lock()
# 0.36: the reader asks for the next comic ahead (``prepare(..., preload=True)``). Such a background extraction
# starts only when the gate is free, one at a time, and gives the gate up as soon as anyone else waits for it
# (``_gate``: per page of a ZIP/TAR, per 4 MB of a PDF; RAR and 7z extract in one call and finish), so the comic
# being read never waits behind the one after it.
_gate_waiting = 0
_gate_count = threading.Lock()
_preloading = threading.Lock()


class Preempted(Exception):
    """A background extraction gave the gate up (someone else needs it), or could not have it."""


@contextmanager
def _gate(background: bool = False) -> Iterator[None]:
    global _gate_waiting
    if background:
        if not _EXTRACT_GATE.acquire(blocking=False):
            raise Preempted("another extraction is running")
    else:
        with _gate_count:
            _gate_waiting += 1
        try:
            _EXTRACT_GATE.acquire()
        finally:
            with _gate_count:
                _gate_waiting -= 1
    try:
        yield
    finally:
        _EXTRACT_GATE.release()


def _yield_if_wanted() -> None:
    if _gate_waiting:
        raise Preempted("the gate is wanted")


def _lock_for(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks[key]


def _cache_root(name: str) -> Path:
    cfg = get_config()
    # extracted comics and the reader's page thumbnails: the reader cache; covers and page previews: the
    # thumbnails folder (both default to <data>/cache, each can be another disk)
    path = (cfg.reader_root if name in ("extract", "thumbs") else cfg.thumbs_root) / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def _comic_tag(comic: Comic) -> str:
    return f"{comic.id}-{int(comic.file_mtime)}"


def page_names(comic: Comic) -> list[str]:
    return json.loads(comic.pages_json or "[]")


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


# an e-book opened from the Dump must not go to the page reader, which would get XHTML as "page images"
NOT_PAGES = "This is an e-book: it opens in the e-book reader"


def has_no_page_images(comic: Comic) -> bool:
    """An e-book read as text: an EPUB's "pages" are its spine documents (``scanner._read_book``), a MOBI/FB2 has
    none. The page reader cannot show them. An EPUB of images read as a comic archive (Comics, Manga) is not one."""
    from .archive import IMAGE_EXTS
    from .book_pages import is_reflowable

    if not is_reflowable(comic):
        return False
    names = page_names(comic)
    return not names or _ext(names[0]) not in IMAGE_EXTS


def read_page(comic: Comic, index: int, pdf_width: int = 1800) -> tuple[bytes, str]:
    """Returns (bytes, extension) of page ``index`` (0-based). ``DamagedPages`` when this page cannot be read."""
    names = page_names(comic)
    if index < 0 or index >= comic.page_count:
        raise IndexError(index)
    local = _ensure_local(comic, names)

    if comic.file_ext == ".pdf" or not names:
        cache = local / "render" / f"{index}-{pdf_width}.jpg"
        if not cache.exists():
            with _lock_for(f"pdf:{comic.id}"):
                if not cache.exists():
                    try:
                        with PdfContainer(local / "source.pdf") as pdf:
                            data = _draw(pdf, index, pdf_width)
                    except Exception as exc:
                        unreadable.record_later(comic.id, exc, where=unreadable.READER)  # read errors only, async
                        raise
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    atomic.write_bytes(cache, data)
        return cache.read_bytes(), ".jpg"

    name = names[index]
    target = (local / name).resolve()
    if local.resolve() not in target.parents:
        raise ArchiveError("Illegal path inside the archive")
    if not target.is_file() and (local / MARKER).exists():
        raise DamagedPages([index])  # the extraction left it out
    return target.read_bytes(), _ext(name)


# what comes before the first absolute path in an error's text ("... No such file or directory: '/data/...'"); a web
# address is no path
_BEFORE_A_PATH = re.compile(r"""^((?:https?://\S*|.)*?)(?:[\s:('"]*(?<![\w.])/|\Z)""", re.DOTALL)


def before_a_path(text: str) -> str:
    """An error's text as every signed-in user may see it: it ends before the first folder of the server."""
    return _BEFORE_A_PATH.match(text[:1000]).group(1)[:300]


def shown_error(comic, exc: BaseException) -> str:
    """Why a file cannot be read, as every signed-in user may see it: without the folders of the server, which
    only administrators know. The log keeps the full text."""
    log.warning("Comic %s cannot be read: %s", comic.id, exc)
    text = (exc.strerror or "") if isinstance(exc, OSError) else str(exc)
    return before_a_path(text) or "The file could not be read."


def _draw(pdf: PdfContainer, index: int, width: int) -> bytes:
    try:
        return pdf.render(index, target_width=width)
    except PdfiumError as exc:  # the document is open: this page only
        raise DamagedPages([index], f"Page {index + 1} cannot be drawn: {exc}") from exc


MARKER = ".complete"  # an extracted copy with this file is whole: a page missing from it is damaged in the file


def _ensure_local(comic: Comic, names: list[str], progress: dict | None = None, *,
                  background: Callable[[], bool] | None = None) -> Path:
    """Extract (or copy, for PDF) the comic into the cache — one sequential read.
    ``progress`` (optional) is updated with done/total while it runs. ``background`` (0.36, the reader's preload
    of the next comic): while it returns True the extraction starts only when no other one runs and stops with
    ``Preempted`` as soon as another waits (the half-extracted folder has no marker: the next extraction starts it
    again); once it returns False (a reader opened that comic) it runs on like any other."""
    root = _cache_root("extract")
    dest = root / _comic_tag(comic)
    marker = dest / MARKER
    if marker.exists():
        os.utime(dest)  # LRU bookkeeping
        return dest
    in_background = background is not None and background()

    def check() -> None:
        if background is not None and background():
            _yield_if_wanted()

    comic_lock = _lock_for(f"extract:{comic.id}")
    if not comic_lock.acquire(blocking=not in_background):
        raise Preempted("this comic is being extracted")
    try:
        try:
            with _gate(in_background):
                damaged = _extract(comic, names, progress, dest, marker, root, check)
        finally:
            comic_lock.release()
        if damaged:
            unreadable.record_later(comic.id, DamagedPages(damaged), where=unreadable.READER)
    except ArchiveError as exc:
        # 0.39: after the lock and the gate are free, on a background thread (never waits for the
        # database here); a full cache disk is an OSError and never recorded (archive.py)
        unreadable.record_later(comic.id, exc, where=unreadable.READER)
        raise
    return dest


def _extract(comic: Comic, names: list[str], progress: dict | None, dest: Path, marker: Path, root: Path,
             check) -> list[int]:
    """The extraction itself, under the comic's lock and the gate; ``check`` may stop it (``Preempted``). Returns the
    pages that cannot be read or are no pictures: they are left out of the copy and the others are read on; only a file
    without a single good page fails."""
    damaged: list[int] = []
    if not marker.exists():
        rmtree_quiet(dest)
        dest.mkdir(parents=True)
        source = Path(comic.path)
        if comic.file_ext == ".pdf" or not names:
            size = source.stat().st_size
            if progress is not None:
                progress.update(unit="bytes", total=size, done=0)
            with open(source, "rb") as src, open(dest / "source.pdf", "wb") as out:
                while chunk := src.read(4 * 1024 * 1024):
                    check()
                    out.write(chunk)
                    if progress is not None:
                        progress["done"] += len(chunk)
        else:
            if progress is not None:
                progress.update(unit="pages", total=len(names), done=0, dir=str(dest))

            def step(i: int) -> None:
                check()
                if progress is not None:
                    progress["done"] = i

            try:
                failed: dict[str, ArchiveError] = {}
                with open_container(source) as container:
                    container.extract_pages(dest, names, on_progress=step, damaged=failed)
                # 0.39: an extractor may exit 0 without a member it did not find
                damaged = [i for i, n in enumerate(names) if n in failed or not _is_page_file(dest / n)]
                if len(damaged) == len(names):
                    raise next(iter(failed.values()), None) or ArchiveError(
                        f"{len(names)} page(s) did not come out of the archive, e.g. {names[0]}")
                for i in damaged:
                    (dest / names[i]).unlink(missing_ok=True)
            except ArchiveError:  # a real read failure of the file (a client that went away is no error)
                rmtree_quiet(dest)  # no marker was written: a half-extracted folder is never served
                raise  # recorded by _ensure_local once the comic's lock and the gate are released
        iostats.record("extract")
        marker.write_text(str(time.time()))
        _trim_extract_cache(root, keep=dest)
    return damaged


def _is_page_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0 and images.is_picture(path)


# --- "prepare for reading" with progress (reader shows a progress bar) ---------------------------

_PREPARE: dict[int, dict] = {}
_PREPARE_GUARD = threading.Lock()
ERROR_KEPT = 30  # seconds a failed preparation waits for the reader that asks how it goes


def _count_files(folder: str | None) -> int:
    if not folder:
        return 0
    total = 0
    for _dirpath, _dirs, files in os.walk(folder):
        total += sum(1 for f in files if not f.startswith("."))
    return total


def prepare(comic: Comic, preload: bool = False) -> dict:
    """Starts extracting the comic into the cache (in the background) and reports progress.

    ``preload`` (0.36): the reader asks for the next comic ahead. At most one such extraction at a time, only when
    no other one runs, and it gives way to any other (``_ensure_local(background=...)``): then it is dropped and
    reported "skipped". A reader that opens the comic meanwhile takes it over (it no longer gives way).

    An extraction that failed is reported once; the next call after that (the user tries again) starts a new one."""
    names = page_names(comic)
    if is_cached(comic):
        return {"state": "ready", "done": comic.page_count, "total": comic.page_count, "unit": "pages"}
    with _PREPARE_GUARD:
        status = _PREPARE.get(comic.id)
        failed = status is not None and status["state"] == "error" and (
            status.get("told") or time.monotonic() - status["failed_at"] > ERROR_KEPT)
        if status is None or failed or status.get("tag") != _comic_tag(comic):
            if preload and not _preloading.acquire(blocking=False):
                return {"state": "skipped", "done": 0, "total": comic.page_count, "unit": "pages"}
            status = {"state": "extracting", "done": 0, "total": comic.page_count, "unit": "pages",
                      "tag": _comic_tag(comic), "preload": preload}
            _PREPARE[comic.id] = status
            snapshot = SimpleNamespace(id=comic.id, path=comic.path, file_ext=comic.file_ext,
                                       file_mtime=comic.file_mtime)
            this = status

            def run() -> None:
                try:
                    while True:
                        try:
                            _ensure_local(snapshot, names, this,  # type: ignore[arg-type]
                                          background=(lambda: this["preload"]) if preload else None)
                            break
                        except Preempted:
                            with _PREPARE_GUARD:
                                if this["preload"]:  # nobody reads it yet: dropped, asked again when opened
                                    if _PREPARE.get(snapshot.id) is this:
                                        del _PREPARE[snapshot.id]
                                    this["state"] = "skipped"
                                    return
                            # a reader opened it meanwhile: extracted for them, like any other
                    this["state"] = "ready"
                    this["done"] = this.get("total", 0)
                except Exception as exc:  # noqa: BLE001 - reported to the reader
                    this.update(state="error", error=shown_error(snapshot, exc), failed_at=time.monotonic())
                finally:
                    if preload:
                        _preloading.release()

            threading.Thread(target=run, name=f"prepare-{comic.id}", daemon=True).start()
        elif not preload and status.get("preload"):
            status["preload"] = False  # the reader opened the comic being preloaded: it is theirs now
    if status["state"] == "extracting" and status.get("unit") == "pages":
        status["done"] = max(status["done"], _count_files(status.get("dir")))  # RAR/7z extract in one call
    answer = {k: v for k, v in dict(status).items() if k not in ("dir", "tag", "preload", "failed_at", "told")}
    if answer["state"] == "error":
        status["told"] = True
    return answer


def _dir_size(path: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


BUNDLE_IN_PROGRESS = "offline.zip.part"  # services/offline.py builds a page bundle inside the extracted copy


def _in_use(folder: Path) -> bool:
    """An extracted copy a page bundle is being built from: never removed under the build."""
    return (folder / BUNDLE_IN_PROGRESS).exists()


def _trim_extract_cache(root: Path, keep: Path) -> None:
    from ..settings_store import read as read_setting

    limit = int(read_setting("extract_cache_mb") or 4096) * 1024 * 1024
    entries = [(p, p.stat().st_mtime, _dir_size(p)) for p in root.iterdir() if p.is_dir()]
    total = sum(e[2] for e in entries)
    for path, _mtime, size in sorted(entries, key=lambda e: e[1]):
        if total <= limit:
            break
        if path == keep or _in_use(path):
            continue
        rmtree_quiet(path)
        total -= size


def expire_unused(days: int) -> int:
    """Removes extracted comics and page thumbnails not used for `days` days (the data disk only; library
    files are never touched). Opening a comic marks its folder as used. Returns the folders removed."""
    if days <= 0:
        return 0
    cutoff = time.time() - days * 86400
    removed = 0
    for name in ("extract", "thumbs"):
        root = get_config().reader_root / name
        if not root.is_dir():
            continue
        for folder in root.iterdir():
            try:
                if folder.is_dir() and folder.stat().st_mtime < cutoff and not _in_use(folder):
                    with _lock_for(f"extract:{folder.name.split('-')[0]}"):
                        rmtree_quiet(folder)
                    removed += 1
            except OSError:
                continue
    return removed


def drop_caches(comic_id: int) -> None:
    for name in ("extract", "thumbs"):
        root = get_config().reader_root / name
        if not root.exists():
            continue
        for p in root.glob(f"{comic_id}-*"):
            rmtree_quiet(p)
    covers = get_config().thumbs_root / "covers"
    if covers.exists():
        for p in covers.glob(f"{comic_id}_*.webp"):
            p.unlink(missing_ok=True)
    from . import previews

    previews.drop(comic_id)


def retag_caches(comic_id: int, old_mtime: float, new_mtime: float, cover_page: int) -> None:
    """The file was rewritten but its pages did not change (e.g. ComicInfo.xml added):
    keep the cached cover/pages instead of reading the file from disk again."""
    root = get_config().thumbs_root
    old_tag, new_tag = f"{comic_id}-{int(old_mtime)}", f"{comic_id}-{int(new_mtime)}"
    if old_tag == new_tag:
        return
    for name in ("extract", "thumbs"):
        src = get_config().reader_root / name / old_tag
        if src.is_dir():
            dst = get_config().reader_root / name / new_tag
            rmtree_quiet(dst)
            src.rename(dst)
    cover = root / "covers" / f"{comic_id}_{cover_page}_{int(old_mtime)}.webp"
    if cover.exists():
        cover.rename(root / "covers" / f"{comic_id}_{cover_page}_{int(new_mtime)}.webp")


def is_cached(comic: Comic) -> bool:
    return (get_config().reader_root / "extract" / _comic_tag(comic) / MARKER).exists()


def page_thumbnail(comic: Comic, index: int, width: int = 300) -> bytes:
    cache = _cache_root("thumbs") / _comic_tag(comic) / f"{index}-{width}.webp"
    if cache.exists():
        return cache.read_bytes()
    # Thumbnails mean "browse many pages": extract the comic once into the cache rather than
    # opening the archive on network storage for every thumbnail.
    data, _ext_ = read_page(comic, index, pdf_width=max(width * 2, 600))
    thumb = images.thumbnail(data, width)
    cache.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_bytes(cache, thumb)
    return thumb


def read_pages_direct(comic: Comic, indexes: list[int], pdf_width: int = 1800) -> list[tuple[bytes, str]]:
    """Read a few pages without caching the whole comic (scans, covers, OCR, language detection).
    The archive is opened once; a solid RAR/7z is decompressed once for all of them. ``DamagedPages`` names those
    of them that cannot be read."""
    read, failed = _read_some(comic, indexes, pdf_width)
    if failed:
        first = next(iter(failed.values()))
        if read or isinstance(first, (MemberDamaged, DamagedPages)):
            raise DamagedPages(list(failed), str(first)) from first
        raise first
    return [read[i] for i in indexes]


def _read_some(comic: Comic, indexes: list[int],
               pdf_width: int) -> tuple[dict[int, tuple[bytes, str]], dict[int, ArchiveError]]:
    """The pages that can be read, and why the others cannot."""
    read: dict[int, tuple[bytes, str]] = {}
    failed: dict[int, ArchiveError] = {}
    names = page_names(comic)
    cached = is_cached(comic)
    if cached or comic.file_ext == ".pdf" or not names:
        with nullcontext() if cached else PdfContainer(Path(comic.path)) as pdf:
            for i in indexes:
                try:
                    read[i] = read_page(comic, i, pdf_width) if pdf is None else (_draw(pdf, i, pdf_width), ".jpg")
                except DamagedPages as exc:
                    failed[i] = exc
        return read, failed
    damaged: dict[str, ArchiveError] = {}
    with open_container(Path(comic.path)) as container:
        try:
            data = container.read_many([names[i] for i in indexes], damaged)
        except ArchiveError as exc:  # none of them came out of a solid archive
            data, damaged = {}, dict.fromkeys((names[i] for i in indexes), exc)
    for i in indexes:
        if data.get(names[i]):
            read[i] = data[names[i]], _ext(names[i])
        else:
            failed[i] = damaged.get(names[i]) or MemberDamaged(f"{names[i]} is empty")
    return read, failed


SAMPLE_TRIES = 3


def read_sample(comic: Comic, indexes: list[int], pdf_width: int = 1800,
                use: Callable[[bytes], Any] = lambda data: data) -> list[tuple[int, Any]]:
    """[(page, ``use`` of its bytes)] for a job that wants a few pages, no matter which. A damaged page, or one whose
    picture ``use`` cannot read, gives way to the next good one and is kept with the file (``unreadable``), so it is
    not chosen again. Raises when no good page is among those tried: then the file counts as unreadable."""
    known = set(unreadable.damaged_pages(comic))
    bad, good = set(known), {}
    failure: Exception | None = None
    for _try in range(SAMPLE_TRIES):
        todo = [i for i in _good_pages(indexes, bad, comic.page_count or 0) if i not in good]
        if not todo:
            break
        read, failed = _read_some(comic, todo, pdf_width)
        bad.update(failed)
        failure = next(iter(failed.values()), failure)
        for i, (data, _ext_) in read.items():
            try:
                good[i] = use(data)
            except Exception as exc:
                if isinstance(exc, images.ImageTooLarge) or not unreadable.is_read_error(exc):
                    raise
                bad.add(i)
                failure = exc
    if not good:
        raise ArchiveError(str(failure) if failure else "None of the pages can be read") from failure
    if bad != known:
        unreadable.record_later(comic.id, DamagedPages(sorted(bad)), where=unreadable.PAGES)
    return sorted(good.items())


def _good_pages(indexes: list[int], bad: set[int], count: int) -> list[int]:
    """``indexes`` with every page of ``bad`` replaced by the nearest good one after it (else before it)."""
    out: list[int] = []
    for i in indexes:
        near = (j for j in (*range(i, count), *range(i - 1, -1, -1)) if j not in bad and j not in out)
        if (page := next(near, None)) is not None:
            out.append(page)
    return out


def read_page_direct(comic: Comic, index: int, pdf_width: int = 1800) -> tuple[bytes, str]:
    """Read a single page without caching the whole comic (used by scans/covers)."""
    return read_pages_direct(comic, [index], pdf_width)[0]


def needs_cover_dimensions(comic: Comic) -> bool:
    """No cover size recorded yet (comics scanned before sizes were kept). 0 x 0 = tried, the file could not be
    read (0.36): never read again for it (a rescan of a changed file records the size anew)."""
    return comic.cover_width is None and bool(comic.page_count) and not comic.missing


def ensure_cover_dimensions(comic: Comic) -> bool:
    """Fills cover_width/height for comics scanned before they were recorded. Costs one page read, so since 0.36
    it runs only in the ``cover_sizes`` job (the duplicates and Dump pages ask for it, ``want_cover_sizes``), never
    in a request. Returns whether a file was read."""
    if not needs_cover_dimensions(comic):
        return False
    comic.cover_width, comic.cover_height = read_cover_size(comic)
    return True


def read_cover_size(comic: Comic) -> tuple[int, int]:
    """The cover page's pixel size, read from the file (one page); (0, 0) when it cannot be read."""
    return read_cover_size_or_error(comic)[0]


def read_cover_size_or_error(comic: Comic) -> tuple[tuple[int, int], BaseException | None]:
    """``read_cover_size`` and why it failed (0.39: the cover_sizes job lists a file it could not read)."""
    try:
        data, _ext_ = read_page_direct(comic, comic.cover_page, pdf_width=1800)
        return images.open_image(data).size, None
    except Exception as exc:  # noqa: BLE001 - unreadable file: the comparison just shows less, and it is not tried again
        return (0, 0), exc


PAGE_SAMPLES = 5  # 0.43: inside pages whose size is read for the best version (services/quality.py)
PAGE_SIZE_EXTS = (".cbz", ".cbr", ".cb7", ".cbt", ".zip", ".rar", ".7z")  # image archives (a PDF renders at any size)


def sample_indexes(page_count: int, k: int = PAGE_SAMPLES) -> list[int]:
    """Up to ``k`` inside pages spread over the comic (not the cover, not the last page: ads, credits)."""
    if page_count <= 2:
        return list(range(page_count))
    inner = list(range(1, page_count - 1))
    if len(inner) <= k:
        return inner
    return sorted({inner[round(i * (len(inner) - 1) / (k - 1))] for i in range(k)})


def needs_page_size(comic: Comic) -> bool:
    return comic.page_width is None and (comic.file_ext or "").lower() in PAGE_SIZE_EXTS and (comic.page_count or 0) > 0


def read_page_size_or_error(comic: Comic) -> tuple[tuple[int, int], BaseException | None]:
    """0.43: the median width and height of the sampled inside pages (image headers only: Pillow reads the size
    without decoding the picture); (0, 0) and the error when the file cannot be read."""
    try:
        return _median_size([data for _, data in read_sample(comic, sample_indexes(comic.page_count))]), None
    except Exception as exc:  # noqa: BLE001 - an unreadable file: rule 2 of the comparison is skipped for it
        return (0, 0), exc


def _median_size(sampled: list[bytes]) -> tuple[int, int]:
    import statistics

    sizes = [images.open_image(data).size for data in sampled]
    if not sizes:
        return 0, 0
    return int(statistics.median(w for w, _ in sizes)), int(statistics.median(h for _, h in sizes))


def middle_sample(names: list[str]) -> str | None:
    """The one page ``strip_size`` looks at first."""
    indexes = sample_indexes(len(names))
    return names[indexes[len(indexes) // 2]] if indexes else None


def strip_size(container, names: list[str], fetched: dict[str, bytes]) -> tuple[int, int] | None:
    """The size of the inside pages of an open archive when they are the strips of a webtoon, else None. One page
    tells an ordinary volume; only when that one is a strip are the other samples read (``sample_indexes``).
    ``fetched``: pages read already (a solid archive's come with its cover, in one pass)."""
    from .reading_direction import is_strip

    try:
        middle = middle_sample(names)
        if middle is None or not is_strip(*images.open_image(fetched.get(middle) or container.read(middle)).size):
            return None
        sampled = [names[i] for i in sample_indexes(len(names))]
        size = _median_size(list(container.read_many(sampled).values()))
    except Exception:  # noqa: BLE001 - an unreadable page: the reader reports it, the direction stays the library's
        return None
    return size if is_strip(*size) else None


# 0.36: comics a page showed without a cover size (duplicates, Dump replacements). Memory only: the scheduler
# hands them to the ``cover_sizes`` job every minute; a GET writes nothing and reads no file.
_wanted_sizes: set[int] = set()
_wanted_lock = threading.Lock()


def want_cover_sizes(comics) -> None:
    ids = [c.id for c in comics if c is not None and needs_cover_dimensions(c)]
    if ids:
        with _wanted_lock:
            _wanted_sizes.update(ids)


def take_wanted_cover_sizes() -> list[int]:
    with _wanted_lock:
        ids = sorted(_wanted_sizes)
        _wanted_sizes.clear()
    return ids


def cover_path(comic: Comic) -> Path:
    return _cache_root("covers") / f"{comic.id}_{comic.cover_page}_{int(comic.file_mtime)}.webp"


def store_cover(comic: Comic, page_data: bytes) -> bytes:
    thumb = images.thumbnail(page_data, 480, quality=82)
    path = cover_path(comic)
    for old in path.parent.glob(f"{comic.id}_*.webp"):
        old.unlink(missing_ok=True)
    atomic.write_bytes(path, thumb)
    return thumb


def cover_bytes(comic: Comic) -> bytes:
    path = cover_path(comic)
    if path.exists():
        return path.read_bytes()
    left = get_config().cache_dir / "covers" / path.name  # not yet carried to a new thumbnails folder
    if left != path and left.exists():
        return left.read_bytes()
    if get_config().thumbs_fallback:
        # the thumbnails disk is missing: its covers show again when it returns; rebuilding them meanwhile
        # would read every comic on the library disks
        raise FileNotFoundError("The thumbnails disk is not available")
    from .isbn_lookup import online_cover_bytes

    if (online := online_cover_bytes(comic)) is not None:  # 0.56: a book's cover from a catalogue, kept in the data
        return store_cover(comic, online)
    if has_no_page_images(comic):  # an e-book: its cover is a picture of the file (the user's pick or its own)
        from .book_cover_images import file_cover

        if (data := file_cover(comic)) is not None:
            return store_cover(comic, data)
    [(_page, data)] = read_sample(comic, [comic.cover_page], 900)  # a damaged cover page: the page after it
    return store_cover(comic, data)
