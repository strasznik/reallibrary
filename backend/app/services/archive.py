"""Uniform access to comic containers: CBZ/ZIP, CBR/RAR, CB7/7Z, CBT/TAR, PDF, EPUB.

The real container type is detected from magic bytes — plenty of ".cbr" files
in the wild are actually ZIP archives (and vice versa).
"""

import errno
import io
import lzma
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import zipfile
import zlib
from collections import OrderedDict
from pathlib import Path, PurePosixPath

import py7zr
import pypdfium2 as pdfium
import rarfile

from .filename_parser import natural_key

BSDTAR = shutil.which("bsdtar")
# 0.39: RARLAB's own unrar (Debian non-free "unrar") is the fallback for RAR archives bsdtar cannot decode (solid
# RAR4, old RAR 2.x/3.x compression: "RAR solid archive support unavailable", "Prefix found"). Measured on
# real-world archives: identical bytes to bsdtar wherever bsdtar reads, complete and CRC-correct where it
# does not. unar is never used: it returned short pages for some WinRAR 5 archives.
def find_unrar() -> str | None:
    """0.53: RARLAB's unrar under any of the names Debian gives it ("unrar" is an alternatives link to
    "unrar-nonfree"; a missing or broken link left the fallback off, so solid RAR4 and non-UTF-8 member names failed
    with bsdtar's own error: "RAR solid archive support unavailable", "Prefix found")."""
    for name in ("unrar", "unrar-nonfree"):
        if found := shutil.which(name):
            return found
    for path in ("/usr/bin/unrar-nonfree", "/usr/lib/unrar-nonfree/unrar"):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


UNRAR = find_unrar()


def _prefer_bsdtar() -> None:
    """libarchive's bsdtar reads RAR5 archives that unar gets wrong (short pages for some WinRAR 5 files).
    rarfile itself only lists archives here (its own pure-Python header parser); members are read by bsdtar,
    then by unrar when bsdtar fails (``RarContainer``). rarfile's tool choice is pinned so that installing unrar
    never makes it rarfile's first choice (``tool_setup(unrar=True, bsdtar=True)`` would prefer unrar), and unar
    is never chosen."""
    try:
        if BSDTAR:
            rarfile.tool_setup(unrar=False, unar=False, sevenzip=False, sevenzip2=False, bsdtar=True, force=True)
        elif UNRAR:
            rarfile.tool_setup(unrar=True, unar=False, sevenzip=False, sevenzip2=False, bsdtar=False, force=True)
    except rarfile.RarCannotExec:
        pass


_prefer_bsdtar()

COMIC_EXTS = {".cbz", ".zip", ".cbr", ".rar", ".cb7", ".7z", ".cbt", ".tar", ".pdf", ".epub"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".bmp", ".tif", ".tiff", ".jxl"}
MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif",
    ".webp": "image/webp", ".avif": "image/avif", ".bmp": "image/bmp", ".tif": "image/tiff",
    ".tiff": "image/tiff", ".jxl": "image/jxl",
}

# PDFium is not thread-safe: every pypdfium2 call goes through this lock.
PDF_LOCK = threading.RLock()


class ArchiveError(Exception):
    pass


class RarToolMissing(RuntimeError):
    """No RAR extractor can run (neither bsdtar nor unrar installed): the setup, not the file (Diagnostics)."""


# 0.39: an extractor that failed for want of room, memory or a writable folder is no broken archive
_SYSTEM_TEXTS = (("no space left", errno.ENOSPC), ("disk full", errno.ENOSPC), ("cannot allocate memory", errno.ENOMEM),
                 ("out of memory", errno.ENOMEM), ("not enough memory", errno.ENOMEM),
                 ("permission denied", errno.EACCES), ("read-only file system", errno.EROFS))
_UNRAR_SYSTEM_EXITS = {5: errno.ENOSPC, 8: errno.ENOMEM, 9: errno.EACCES}  # write error, out of memory, cannot create


class MemberDamaged(ArchiveError):
    """One member of an archive cannot be unpacked; the archive itself opens and the others may be fine."""


class DamagedPages(ArchiveError):
    """Some pages of a file cannot be read or are no pictures, and the others can: never the whole file
    (``unreadable.record`` keeps their numbers). ``pages``: their indexes, 0-based."""

    def __init__(self, pages: list[int], message: str | None = None):
        self.pages = sorted(set(pages))
        super().__init__(message or f"Damaged pages: {', '.join(str(i + 1) for i in self.pages)}")


# what a member that cannot be unpacked raises while the archive itself opens: a checksum, cut or unknown compressed
# data. Never an OSError with a number (the disk or the network share: every member would fail the same way).
_MEMBER_ERRORS = (zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, NotImplementedError)


def _rarfile_error(exc: Exception) -> Exception:
    """rarfile's tool failures: a write, create or memory failure is this machine's, not the archive's."""
    if isinstance(exc, rarfile.RarCannotExec):  # a missing tool is a configuration error
        return RarToolMissing(f"No RAR tool can run here ({exc}): install bsdtar (libarchive-tools) or unrar")
    numbers = {rarfile.RarWriteError: errno.ENOSPC, rarfile.RarCreateError: errno.EACCES,
               rarfile.RarMemoryError: errno.ENOMEM}
    for cls, number in numbers.items():
        if isinstance(exc, cls):
            return OSError(number, f"RAR extraction failed: {exc}")
    return ArchiveError(f"RAR extraction failed: {exc}")


def _machine_oserror(exc: OSError) -> bool:
    """0.40: an OSError opening an archive or starting its tool that says nothing about the file (EMFILE, ENFILE,
    ENOMEM, ENOSPC, EACCES, the file moved away): it stays an OSError, so the scanner reads the file again later
    instead of listing it as unreadable. Only the read-error numbers ``unreadable`` counts (EIO, ...) and an OSError
    without a number become an ArchiveError, as before."""
    from .unreadable import _READ_ERRNOS

    return exc.errno is not None and exc.errno not in _READ_ERRNOS


# 0.45: an extractor that hangs (a stalled disk read, a pathological archive) must not hold the
# main lane for ever: bsdtar and unrar get TOOL_TIMEOUT_FLOOR seconds plus TOOL_TIMEOUT_PER_GB per GB of the file
TOOL_TIMEOUT_FLOOR = 120.0
TOOL_TIMEOUT_PER_GB = 60.0


def tool_timeout(path: Path) -> float:
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    return TOOL_TIMEOUT_FLOOR + TOOL_TIMEOUT_PER_GB * size / 1024 ** 3


def _run_tool(tool: str, args: list[str], path: Path) -> subprocess.CompletedProcess:
    """subprocess.run with ``tool_timeout``. A timeout (the tool is killed) is an OSError with ETIMEDOUT: a problem
    of this machine or this moment (0.40 ``read_pending`` rules), never an unreadable file; it is read again later."""
    timeout = tool_timeout(path)
    try:
        return subprocess.run(args, capture_output=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise OSError(errno.ETIMEDOUT, f"{tool} took longer than {timeout:.0f} s on {path.name}; "
                                       "it is read again later") from None


def _system_failure(tool: str, returncode: int, err: str) -> OSError | None:
    """The OSError (not counted as an unreadable file, ``unreadable.is_read_error``) for an extractor exit that is
    a problem of this machine: "No space left on device" and the like, unrar exit 5/8/9."""
    low = err.lower()
    for text, number in _SYSTEM_TEXTS:
        if text in low:
            return OSError(number, f"{tool}: {err or returncode}")
    if tool == "unrar" and returncode in _UNRAR_SYSTEM_EXITS:
        return OSError(_UNRAR_SYSTEM_EXITS[returncode], f"unrar exit {returncode}: {err}")
    return None


def detect_kind(path: Path) -> str:
    with open(path, "rb") as fh:
        head = fh.read(512)
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return "zip"
    if head.startswith(b"Rar!\x1a\x07"):
        return "rar"
    if head.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if head.startswith(b"%PDF") or b"%PDF" in head[:64]:
        return "pdf"
    if len(head) > 262 and head[257:262] == b"ustar":
        return "tar"
    # fall back to the extension
    ext = path.suffix.lower()
    return {
        ".cbz": "zip", ".zip": "zip", ".epub": "zip", ".cbr": "rar", ".rar": "rar",
        ".cb7": "7z", ".7z": "7z", ".cbt": "tar", ".tar": "tar", ".pdf": "pdf",
    }.get(ext, "unknown")


def _is_safe_member(name: str) -> bool:
    p = PurePosixPath(name.replace("\\", "/"))
    return not p.is_absolute() and ".." not in p.parts


# 0.74 (security hardening): a member is read into memory only up to these sizes, checked against the size the
# archive declares BEFORE reading (zipfile never returns more than the declared size; the CRC check catches a lie).
# Generous: the largest real page seen is far below; a 300 MB "page" is a broken or hostile file.
MAX_PAGE_BYTES = 300 * 1024 * 1024
MAX_XML_BYTES = 64 * 1024 * 1024  # container.xml, an OPF, ComicInfo.xml, Office metadata
MAX_EXTRACT_BYTES = 64 * 1024 ** 3  # everything one pass over a solid archive (RAR, 7z) may write to disk


def check_member_size(name: str, size: int | None, cap: int | None = None) -> None:
    cap = MAX_PAGE_BYTES if cap is None else cap
    if size is not None and size > cap:
        raise ArchiveError(f"Member {name} is too large to read ({size // (1024 * 1024)} MB, at most "
                           f"{cap // (1024 * 1024)} MB)")


def check_extract(dest: Path, names: list[str], sizes: dict[str, int | None]) -> None:
    """Before a solid archive is unpacked into ``dest`` in one pass, by the sizes its listing declares: a page at most
    ``MAX_PAGE_BYTES`` (as when it is read alone), all members within ``MAX_EXTRACT_BYTES`` and the room on the disk
    (an OSError: the disk's problem, not a broken file)."""
    for name in names:
        if _is_page(name):
            check_member_size(name, sizes.get(name))
    total = sum(sizes.get(name) or 0 for name in names)
    if total > MAX_EXTRACT_BYTES:
        raise ArchiveError(f"The archive is too large to unpack ({total // 1024 ** 3} GB, at most "
                           f"{MAX_EXTRACT_BYTES // 1024 ** 3} GB)")
    folder = next((p for p in (dest, *dest.parents) if p.is_dir()), None)
    if folder is not None and total > shutil.disk_usage(folder).free:
        raise OSError(errno.ENOSPC, "No room to unpack the archive", str(folder))


def zip_read_capped(zf: zipfile.ZipFile, name: str, cap: int | None = None) -> bytes:
    """``zf.read(name)`` after checking the declared size (``cap`` default MAX_XML_BYTES). KeyError for a
    missing member, like zf.read."""
    info = zf.getinfo(name)
    check_member_size(name, info.file_size, MAX_XML_BYTES if cap is None else cap)
    return zf.read(name)


def _regular_inside(dest: Path, name: str) -> Path:
    """0.74 (security hardening): the extracted member ``name`` as a REGULAR file inside ``dest`` (lstat: a symlink
    an extractor created from a link member is never followed, nor a linked folder on the way)."""
    import stat

    target = dest / name
    try:
        mode = target.lstat().st_mode
        inside = dest.resolve() in target.resolve().parents
    except (OSError, RuntimeError):
        raise ArchiveError(f"Extraction failed: {name} did not come out of the archive") from None
    if not stat.S_ISREG(mode) or not inside:
        raise ArchiveError(f"Unsafe member in archive: {name} is not a regular file")
    return target


def _is_page(name: str) -> bool:
    norm = name.replace("\\", "/")
    base = norm.rsplit("/", 1)[-1]
    if not base or base.startswith(".") or "__MACOSX/" in norm:
        return False
    return PurePosixPath(base).suffix.lower() in IMAGE_EXTS and _is_safe_member(norm)


def sort_pages(names: list[str]) -> list[str]:
    return sorted(names, key=lambda n: natural_key(n.replace("\\", "/")))


class ComicContainer:
    kind = "unknown"
    solid = False  # random access is expensive -> extract to cache before reading

    def __init__(self, path: Path):
        from .. import iostats
        from ..config import get_config

        self.path = path
        cfg = get_config()
        self._skip_io = cfg.cache_dir in path.parents or cfg.reader_root in path.parents
        if not self._skip_io:  # the cache does not count
            iostats.record("archive_open")

    def page_names(self) -> list[str]:
        raise NotImplementedError

    def page_count(self) -> int:
        return len(self.page_names())

    def read(self, name: str) -> bytes:
        raise NotImplementedError

    def read_many(self, names: list[str], damaged: dict[str, ArchiveError] | None = None) -> dict[str, bytes]:
        """Several members at once. A solid archive (RAR, 7z) is decompressed once for all
        of them instead of once per member — e.g. 12 OCR candidate pages = one pass. ``damaged``: as in
        ``extract_pages``."""
        if not self.solid or len(names) <= 1:
            out = {}
            for name in names:
                try:
                    out[name] = self.read(name)
                except ArchiveError as exc:
                    if damaged is None:
                        raise
                    damaged[name] = exc
            return out
        with tempfile.TemporaryDirectory() as tmp:
            self.extract_pages(Path(tmp), names, damaged=damaged)
            out: dict[str, bytes] = {}
            for name in names:
                try:
                    out[name] = _regular_inside(Path(tmp), name).read_bytes()
                except ArchiveError:
                    continue  # missing, or a link: not a page
            return out

    def read_member_ci(self, wanted: str) -> bytes | None:
        """Read a non-page member (e.g. ComicInfo.xml), case-insensitive, any folder."""
        name = self.find_member_ci(wanted)
        return self.read(name) if name is not None else None

    def find_member_ci(self, wanted: str) -> str | None:
        """The archive name of a non-page member (e.g. ComicInfo.xml), case-insensitive, any folder: from the
        listing only, nothing is decompressed."""
        for name in self.all_names():
            if name.replace("\\", "/").rsplit("/", 1)[-1].lower() == wanted.lower():
                return name
        return None

    def all_names(self) -> list[str]:
        return []

    def member_checksums(self) -> dict[str, tuple[int, int]] | None:
        """{member name: (uncompressed size, CRC-32)} from the archive's directory, without decompressing
        anything; None when the format keeps no CRC per member (TAR, PDF). A member without a CRC is left out."""
        return None

    def extract_pages(self, dest: Path, names: list[str], on_progress=None,
                      damaged: dict[str, ArchiveError] | None = None) -> None:
        """The members as files below ``dest``. One that cannot be read fails them all, unless the caller gives
        ``damaged``: such members are noted there with their error and the others come out; only when none does, the
        error is raised."""
        root = dest.resolve()
        for i, name in enumerate(names, 1):
            target = (dest / name).resolve()
            if not _is_safe_member(name) or root not in target.parents:
                raise ArchiveError(f"Unsafe member name in archive: {name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                data = self.read(name)
            except ArchiveError as exc:
                if damaged is None or len(damaged) + 1 == len(names):
                    raise
                damaged[name] = exc
            else:
                target.write_bytes(data)
            if on_progress:
                on_progress(i)

    def _keep_whole(self, dest: Path, names: list[str], damaged: dict[str, ArchiveError], exc: ArchiveError) -> None:
        """After a one-pass extraction failed: the members that came out whole, by the size and CRC-32 of the
        archive's own listing, stay in ``dest``; the others are noted in ``damaged``. None: ``exc`` is raised."""
        listed = self.member_checksums() or {}
        sizes = self._listed_sizes()
        for name in names:
            try:
                file = _regular_inside(dest, name)
            except ArchiveError:
                damaged[name] = exc
                continue
            data = file.read_bytes()
            size, crc = listed.get(name, (sizes.get(name), None))
            if not data or size is not None and len(data) != size or crc is not None and zlib.crc32(data) != crc:
                file.unlink()
                damaged[name] = exc
        if len(damaged) == len(names):
            raise exc

    def _listed_sizes(self) -> dict[str, int | None]:
        return {}

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class ZipContainer(ComicContainer):
    kind = "zip"

    def __init__(self, path: Path):
        super().__init__(path)
        try:
            self._zf = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            raise ArchiveError(f"Corrupt ZIP archive: {exc}") from exc

    def all_names(self) -> list[str]:
        # 0.74: a member stored as a Unix symlink is no page (zipfile would hand out the link text)
        return [i.filename for i in self._zf.infolist() if not i.is_dir() and (i.external_attr >> 16) & 0o170000 != 0o120000]

    def page_names(self) -> list[str]:
        return sort_pages([n for n in self.all_names() if _is_page(n)])

    def member_checksums(self) -> dict[str, tuple[int, int]]:
        return {i.filename: (i.file_size, i.CRC) for i in self._zf.infolist() if not i.is_dir()}

    def read(self, name: str) -> bytes:
        from .. import iostats

        try:
            data = zip_read_capped(self._zf, name, MAX_PAGE_BYTES)
        except _MEMBER_ERRORS as exc:
            raise MemberDamaged(f"{name} is damaged ({exc or type(exc).__name__})") from exc
        if self._zf.filename and not self._skip_io:
            iostats.record("archive_member", read=self._zf.getinfo(name).compress_size)
        return data

    def close(self) -> None:
        self._zf.close()


# 0.45: archives bsdtar could not read, by (path, size, mtime): every later container of the same file goes to
# unrar at once (otherwise the log fills with "bsdtar cannot read" lines for the same files, one per container)
_BSDTAR_FAILED: "OrderedDict[tuple, None]" = OrderedDict()
_BSDTAR_FAILED_MAX = 2048
_BSDTAR_FAILED_LOCK = threading.Lock()


def _file_stamp(path) -> tuple | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (str(path), st.st_size, st.st_mtime_ns)


class RarContainer(ComicContainer):
    kind = "rar"
    solid = True

    @property
    def _bsdtar_failed(self) -> bool:
        """0.39: bsdtar failed on this archive: unrar reads the rest. 0.45: remembered for the file (one stat per
        container), not only for this container."""
        if "_bsdtar_state" not in self.__dict__:
            stamp = self.__dict__["_bsdtar_stamp"] = _file_stamp(self.path)
            with _BSDTAR_FAILED_LOCK:
                known = stamp is not None and stamp in _BSDTAR_FAILED
                if known:
                    _BSDTAR_FAILED.move_to_end(stamp)
            self.__dict__["_bsdtar_state"] = known
        return self.__dict__["_bsdtar_state"]

    def __init__(self, path: Path):
        super().__init__(path)
        try:
            self._rf = rarfile.RarFile(path)
        except (rarfile.Error, OSError) as exc:
            if isinstance(exc, OSError) and _machine_oserror(exc):
                raise
            raise ArchiveError(f"Cannot open RAR: {exc}") from exc

    def all_names(self) -> list[str]:
        # 0.74: symlink members (``rar a -ol``) are never pages or members to read
        return [i.filename for i in self._rf.infolist() if not i.is_dir() and not i.is_symlink()]

    def _check_size(self, name: str) -> None:
        getinfo = getattr(getattr(self, "_rf", None), "getinfo", None)
        try:
            size = getinfo(name).file_size if getinfo is not None else None
        except (KeyError, rarfile.Error, AttributeError):
            size = None
        check_member_size(name, size if isinstance(size, int) else None)

    def _is_link(self, name: str) -> bool:
        getinfo = getattr(getattr(self, "_rf", None), "getinfo", None)
        if getinfo is None:
            return False
        try:
            info = getinfo(name)
        except (KeyError, rarfile.Error):
            return False  # not listed: _check_extracted still refuses a link that comes out
        is_symlink = getattr(info, "is_symlink", None)
        return bool(is_symlink()) if callable(is_symlink) else False

    def member_checksums(self) -> dict[str, tuple[int, int]]:
        # RAR5 may store a BLAKE2 hash instead of a CRC-32: such members are left out (no "same pages" then)
        return {i.filename: (i.file_size, i.CRC) for i in self._rf.infolist()
                if not i.is_dir() and isinstance(i.CRC, int) and not i.blake2sp_hash
                and not i.needs_password()}

    def page_names(self) -> list[str]:
        return sort_pages([n for n in self.all_names() if _is_page(n)])

    def read(self, name: str) -> bytes:
        if not _is_safe_member(name):
            raise ArchiveError(f"Unsafe member name in archive: {name}")
        if self._is_link(name):
            raise ArchiveError(f"Unsafe member in archive: {name} is a symbolic link")
        self._check_size(name)
        if BSDTAR and not self._bsdtar_failed:
            # rarfile's own bsdtar call is broken for RAR5 members it first copies into a temp archive
            # ("-f -- tmp.rar"), so the member is streamed straight from the archive
            try:
                # -q (--fast-read): stop at the first match instead of reading the archive to its very end
                run = self._bsdtar(["-q", "--to-stdout"], [name])
                if not run.stdout:
                    raise ArchiveError(f"RAR extraction failed: empty member {name}")
                return run.stdout
            except ArchiveError as exc:
                if not UNRAR:
                    raise
                self._note_bsdtar_failed(exc)
        if UNRAR:
            try:
                return self._unrar_read(name)
            except ArchiveError as exc:
                # 0.53: a name unrar does not match (a RAR4 name in an old code page: bsdtar's "Prefix found"):
                # the archive whole, the member found by its size and CRC
                with tempfile.TemporaryDirectory() as tmp:
                    try:
                        self._unrar_by_content(Path(tmp), [name])
                    except ArchiveError:
                        raise self._both_failed(exc) from exc
                    return _regular_inside(Path(tmp), name).read_bytes()
        try:
            return self._rf.read(name)
        except rarfile.Error as exc:
            raise _rarfile_error(exc) from exc

    def extract_pages(self, dest: Path, names: list[str], on_progress=None,
                      damaged: dict[str, ArchiveError] | None = None) -> None:
        safe = [n for n in names if _is_safe_member(n) and not self._is_link(n)]
        check_extract(dest, safe, self._listed_sizes())
        try:
            self._extract_together(dest, safe)
        except ArchiveError as exc:
            if damaged is None:
                raise
            self._keep_whole(dest, safe, damaged, exc)
        if on_progress:
            on_progress(len(safe))

    def _extract_together(self, dest: Path, safe: list[str]) -> None:
        done = False
        if BSDTAR and not self._bsdtar_failed:
            try:
                self._extract_with_bsdtar(dest, safe)
                done = True
            except ArchiveError as exc:
                if not UNRAR:
                    raise
                self._note_bsdtar_failed(exc)
        if done:
            try:
                self._check_extracted(dest, safe)
            except ArchiveError as exc:  # bsdtar said yes, yet a page is missing: unrar reads the archive instead
                if not UNRAR:
                    raise
                self._note_bsdtar_failed(exc)
                done = False
        if not done and UNRAR:
            try:
                self._extract_with_unrar(dest, safe)
                self._check_extracted(dest, safe)
            except ArchiveError as exc:  # 0.53: names unrar does not match: the whole archive, matched by content
                try:
                    self._unrar_by_content(dest, safe)
                except ArchiveError:
                    raise self._both_failed(exc) from exc
        elif not done:
            # rarfile spawns one process per member here (solid archives are decompressed again each time)
            try:
                self._rf.extractall(path=str(dest), members=safe)
            except rarfile.Error as exc:
                raise _rarfile_error(exc) from exc

    def _listed_sizes(self) -> dict[str, int | None]:
        return {i.filename: i.file_size for i in self._rf.infolist()} if getattr(self, "_rf", None) else {}

    def _check_extracted(self, dest: Path, names: list[str]) -> None:
        """0.39: neither ``bsdtar -q`` nor ``unrar x -n@list`` reports a requested member it did not find
        (both exit 0), so every member asked for must be there afterwards, with its size from the archive's own
        listing (or at least one byte)."""
        listed = self._listed_sizes()
        for name in names:
            try:  # 0.74: lstat, a regular file inside dest; a link is never followed
                size = _regular_inside(dest, name).lstat().st_size
            except ArchiveError as exc:
                raise ArchiveError(f"RAR extraction failed: {exc}") from None
            want = listed.get(name)
            if (want is not None and size != want) or (want is None and size == 0):
                raise ArchiveError(f"RAR extraction failed: {name} came out with {size} of {want} bytes")

    def _both_failed(self, exc: ArchiveError) -> ArchiveError:
        """0.53: the error when unrar failed too: what bsdtar AND unrar said (the log showed only bsdtar's reason
        for archives unrar was asked about as well, so a failure could not be told from a missing fallback)."""
        first = self.__dict__.get("_bsdtar_error")
        text = str(exc).removeprefix("RAR extraction failed").strip().removeprefix("(unrar)").lstrip(": ")
        if first:
            return ArchiveError(f"RAR extraction failed: {first}; unrar: {text}")
        return ArchiveError(f"RAR extraction failed (unrar): {text}")

    def _unrar_by_content(self, dest: Path, names: list[str]) -> None:
        """0.53: unrar did not give a member under the name rarfile lists (a RAR4 member name in an old code page,
        decoded one way by rarfile and another by unrar): the whole archive goes to a hidden folder and each member
        asked for is the file of its size and CRC-32 (its size alone when that is unique: RAR5 may keep no CRC)."""
        listing = getattr(self, "_rf", None)
        if listing is None:
            raise ArchiveError("RAR extraction failed: no listing to match the members by content")
        wanted = {i.filename: (i.file_size, i.CRC if isinstance(i.CRC, int) else None)
                  for i in listing.infolist() if i.filename in set(names)}
        with tempfile.TemporaryDirectory(dir=dest if dest.is_dir() else None, prefix=".rc-unrar-") as tmp:
            self._extract_with_unrar(Path(tmp), [])
            files = [f for f in Path(tmp).rglob("*") if f.is_file() and not f.is_symlink()]  # no links
            by_size: dict[int, list[Path]] = {}
            for f in files:
                by_size.setdefault(f.stat().st_size, []).append(f)
            for name, (size, crc) in wanted.items():
                target = dest / name
                if target.is_file() and not target.is_symlink() and target.stat().st_size == size:
                    continue  # it did come out under its name
                if target.is_symlink():
                    target.unlink()  # a link left by the first try is replaced, never written through
                found = [f for f in by_size.get(size, []) if crc is None or zlib.crc32(f.read_bytes()) == crc]
                if len(found) != 1 and crc is None:
                    continue
                if found:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(found[0], target)
        self._check_extracted(dest, names)

    def _note_bsdtar_failed(self, exc: ArchiveError) -> None:
        """bsdtar could not decode this archive: every further read of it goes to unrar at once (a solid
        archive would otherwise be decompressed twice per read)."""
        import logging

        self.__dict__["_bsdtar_state"] = True
        self.__dict__["_bsdtar_error"] = str(exc).removeprefix("RAR extraction failed").lstrip(": ")
        stamp = self.__dict__.get("_bsdtar_stamp") or _file_stamp(self.path)
        if stamp is not None:
            with _BSDTAR_FAILED_LOCK:
                _BSDTAR_FAILED[stamp] = None
                _BSDTAR_FAILED.move_to_end(stamp)
                while len(_BSDTAR_FAILED) > _BSDTAR_FAILED_MAX:
                    _BSDTAR_FAILED.popitem(last=False)
        logging.getLogger(__name__).info("bsdtar cannot read %s (%s); reading it with unrar", self.path, exc)

    def _extract_with_bsdtar(self, dest: Path, names: list[str]) -> None:
        """One pass over the archive for every member, stopping once each has been found (-q, --fast-read), not
        at the end of the archive. bsdtar -q does NOT fail for a member it did not find: ``extract_pages`` checks
        afterwards that every member is there (``_check_extracted``)."""
        dest.mkdir(parents=True, exist_ok=True)
        self._bsdtar(["-q", "-C", str(dest)], names)

    def _bsdtar(self, options: list[str], names: list[str]) -> subprocess.CompletedProcess:
        """Runs ``bsdtar -x`` on the archive for the given members. They are patterns to bsdtar, so glob
        characters are escaped, and they go through a list file (a name starting with "-" is no option then)."""
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".lst", delete=False) as lst:
            lst.write("".join(re.sub(r"([\\*?\[])", r"\\\1", n) + "\n" for n in names))
        try:
            run = _run_tool("bsdtar", [BSDTAR, "-x", *options, "-f", str(self.path), "-T", lst.name], self.path)
        except OSError as exc:
            if _machine_oserror(exc):  # no process could start (EMFILE, ENOMEM, ...): this machine
                raise
            raise ArchiveError(f"RAR extraction failed: {exc}") from exc
        finally:
            os.unlink(lst.name)
        if run.returncode != 0:
            err = run.stderr.decode("utf-8", "replace").strip()[-300:]
            if (system := _system_failure("bsdtar", run.returncode, err)) is not None:
                raise system
            raise ArchiveError(f"RAR extraction failed: {err or run.returncode}")
        return run

    # unrar switches: never ask for a password (-p-), ignore any rar.ini/RAR environment (-cfg-), no messages but
    # errors; "--" ends the switches, so an archive or member name starting with "-" is no switch
    _UNRAR_SWITCHES = ["-p-", "-cfg-", "-y"]

    def _unrar_read(self, name: str) -> bytes:
        """One member to stdout with ``unrar p``. unrar treats "*" and "?" as wildcards and has no escape for
        them: such a (rare) name is extracted with the whole archive and picked from there."""
        if any(ch in name for ch in "*?"):
            with tempfile.TemporaryDirectory() as tmp:
                self._extract_with_unrar(Path(tmp), [])
                return _regular_inside(Path(tmp), name).read_bytes()
        run = self._unrar(["p", "-idq"], [name])  # 0.53: -idq (was -inul): its error text reaches the log
        if not run.stdout:
            raise ArchiveError(f"RAR extraction failed: empty member {name}")
        return run.stdout

    def _extract_with_unrar(self, dest: Path, names: list[str]) -> None:
        """Every member in one pass (``unrar x``, paths kept, files overwritten). ``names`` empty or holding a
        wildcard character: the whole archive. The members go through a UTF-8 list file (-scfl -n@list)."""
        dest.mkdir(parents=True, exist_ok=True)
        whole = not names or any(ch in n for n in names for ch in "*?")
        if whole:
            sizes = self._listed_sizes()
            check_extract(dest, list(sizes), sizes)
        self._unrar(["x", "-o+", "-idq"], [] if whole else names, dest=dest)

    def _unrar(self, options: list[str], names: list[str], dest: Path | None = None) -> subprocess.CompletedProcess:
        """Runs unrar. Members always go through a UTF-8 include list (``-scfl -n@list``), even a single one:
        on the command line unrar reads a name starting with "@" as a list file, even after "--" (0.39:
        a member "@at.jpg" failed)."""
        lst_name = None
        args = [UNRAR, *options, *self._UNRAR_SWITCHES]
        try:
            if names:
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".lst", delete=False) as lst:
                    lst.write("".join(n + "\n" for n in names))
                lst_name = lst.name
                args += ["-scfl", f"-n@{lst_name}"]
            args += ["--", str(self.path)]
            if dest is not None:
                args.append(str(dest).rstrip("/") + "/")
            run = _run_tool("unrar", args, self.path)
        except OSError as exc:
            if _machine_oserror(exc):
                raise
            raise ArchiveError(f"RAR extraction failed (unrar): {exc}") from exc
        finally:
            if lst_name:
                os.unlink(lst_name)
        if run.returncode != 0:
            err = run.stderr.decode("utf-8", "replace").strip()[-300:]
            if (system := _system_failure("unrar", run.returncode, err)) is not None:
                raise system
            raise ArchiveError(f"RAR extraction failed (unrar): {err or run.returncode}")
        return run

    def close(self) -> None:
        self._rf.close()


class SevenZipContainer(ComicContainer):
    kind = "7z"
    solid = True

    def __init__(self, path: Path):
        super().__init__(path)
        try:
            with py7zr.SevenZipFile(path, "r") as zf:
                listing = [i for i in zf.list() if not i.is_directory and not i.is_symlink]  # no links
        except (py7zr.Bad7zFile, OSError) as exc:
            if isinstance(exc, OSError) and _machine_oserror(exc):
                raise
            raise ArchiveError(f"Cannot open 7z: {exc}") from exc
        self._names = [i.filename for i in listing]
        self._sizes = {i.filename: i.uncompressed for i in listing}
        self._checksums = {i.filename: (i.uncompressed, i.crc32) for i in listing if isinstance(i.crc32, int)}

    def all_names(self) -> list[str]:
        return list(self._names)

    def member_checksums(self) -> dict[str, tuple[int, int]]:
        return dict(self._checksums)

    def page_names(self) -> list[str]:
        return sort_pages([n for n in self._names if _is_page(n)])

    def read(self, name: str) -> bytes:
        size = getattr(self, "_sizes", {}).get(name)
        check_member_size(name, size if isinstance(size, int) else None)
        with tempfile.TemporaryDirectory() as tmp:
            self.extract_pages(Path(tmp), [name])
            return _regular_inside(Path(tmp), name).read_bytes()

    def _listed_sizes(self) -> dict[str, int | None]:
        return getattr(self, "_sizes", {})

    def extract_pages(self, dest: Path, names: list[str], on_progress=None,
                      damaged: dict[str, ArchiveError] | None = None) -> None:
        listed = set(self._names)  # symlink members are not listed, so never extracted
        safe = [n for n in names if _is_safe_member(n) and n in listed]
        check_extract(dest, safe, self._listed_sizes())
        try:
            with py7zr.SevenZipFile(self.path, "r") as zf:
                zf.extract(path=dest, targets=safe)
        except (*_MEMBER_ERRORS, py7zr.exceptions.ArchiveError, py7zr.exceptions.PasswordRequired) as exc:
            failed = ArchiveError(f"7z extraction failed: {type(exc).__name__} {exc}".rstrip())
            if damaged is None:
                raise failed from exc
            self._keep_whole(dest, safe, damaged, failed)


class TarContainer(ComicContainer):
    kind = "tar"

    def __init__(self, path: Path):
        super().__init__(path)
        try:
            self._tf = tarfile.open(path)
        except tarfile.TarError as exc:
            raise ArchiveError(f"Cannot open TAR: {exc}") from exc

    def all_names(self) -> list[str]:
        return [m.name for m in self._tf.getmembers() if m.isfile()]

    def page_names(self) -> list[str]:
        return sort_pages([n for n in self.all_names() if _is_page(n)])

    def read(self, name: str) -> bytes:
        check_member_size(name, self._tf.getmember(name).size)  # KeyError for a missing one, as before
        fh = self._tf.extractfile(name)
        if fh is None:
            raise ArchiveError(f"Missing member {name}")
        try:
            return fh.read()
        except (tarfile.TarError, *_MEMBER_ERRORS) as exc:
            raise MemberDamaged(f"{name} is damaged ({exc or type(exc).__name__})") from exc

    def close(self) -> None:
        self._tf.close()


JPEG_MAX = 65500  # libjpeg's limit per side ("Maximum supported image dimension is 65500 pixels")
RENDER_MAX_PIXELS = 40_000_000  # ~120 MB as RGB: a page is rendered within this


def render_scale(width: float, height: float, target_width: int) -> float:
    """The scale a PDF page is rendered at: ``target_width`` wide (0.5x to 4x), but (0.39) never taller or
    wider than JPEG allows and never more than RENDER_MAX_PIXELS: a long strip of 50 x 14400 pt was 57600 px tall at
    4x (and a taller one failed to encode)."""
    scale = max(0.5, min(4.0, target_width / width))
    return min(scale, (JPEG_MAX - 1) / height, (JPEG_MAX - 1) / width, (RENDER_MAX_PIXELS / (width * height)) ** 0.5)


class PdfContainer(ComicContainer):
    """PDF pages are rendered to JPEG on demand."""

    kind = "pdf"

    def __init__(self, path: Path):
        super().__init__(path)
        with PDF_LOCK:
            try:
                self._pdf = pdfium.PdfDocument(str(path))
                self._count = len(self._pdf)
            except pdfium.PdfiumError as exc:
                raise ArchiveError(f"Cannot open PDF: {exc}") from exc

    def page_names(self) -> list[str]:
        return [f"{i + 1:04d}.jpg" for i in range(self._count)]

    def page_count(self) -> int:
        return self._count

    def read(self, name: str) -> bytes:
        return self.render(int(name.split(".")[0]) - 1)

    def render(self, index: int, target_width: int = 1800, quality: int = 88) -> bytes:
        with PDF_LOCK:
            page = self._pdf[index]
            try:
                width = page.get_width() or 1
                height = page.get_height() or 1
                scale = render_scale(width, height, target_width)
                image = page.render(scale=scale).to_pil().convert("RGB")
            finally:
                page.close()
        buf = io.BytesIO()
        image.save(buf, "JPEG", quality=quality, optimize=True)
        return buf.getvalue()

    def page_text(self, index: int) -> str:
        with PDF_LOCK:
            page = self._pdf[index]
            try:
                textpage = page.get_textpage()
                try:
                    return textpage.get_text_bounded() or ""
                finally:
                    textpage.close()
            finally:
                page.close()

    def page_layout(self, index: int) -> tuple[int, int, float] | None:
        """(characters of the page's text layer, image objects drawn on it, the share of the page they cover, 0..1) of
        one page; None when the page cannot be read. The share is the sum of the images' areas: a scan cut into strips
        covers its page too. Nothing is rendered: only the page's objects are walked (services/text_pdf.py)."""
        import pypdfium2.raw as pdfium_c

        with PDF_LOCK:
            try:
                page = self._pdf[index]
            except Exception:  # noqa: BLE001 - a broken page is "unknown", never a scan error
                return None
            try:
                textpage = page.get_textpage()
                try:
                    chars = max(textpage.count_chars(), 0)
                finally:
                    textpage.close()
                images, covered = 0, 0.0
                for image in page.get_objects(filter=[pdfium_c.FPDF_PAGEOBJ_IMAGE], max_depth=2):
                    images += 1
                    left, bottom, right, top = image.get_bounds()
                    covered += abs((right - left) * (top - bottom))
                return chars, images, min(1.0, covered / ((page.get_width() * page.get_height()) or 1))
            except Exception:  # noqa: BLE001
                return None
            finally:
                page.close()

    def page_look(self, index: int) -> tuple[float, float] | None:
        """``images.page_look`` of one page, drawn small (about 240 pixels wide); None when it cannot be drawn."""
        from .images import page_look

        with PDF_LOCK:
            try:
                page = self._pdf[index]
            except Exception:  # noqa: BLE001 - a broken page is "unknown", never a scan error
                return None
            try:
                width, height = page.get_width() or 1, page.get_height() or 1
                return page_look(page.render(scale=min(1.0, 240 / width, 1200 / height)).to_pil())
            except Exception:  # noqa: BLE001
                return None
            finally:
                page.close()

    def metadata(self) -> dict[str, str]:
        """PDF document info (Title, Author, CreationDate, ...); empty values dropped."""
        with PDF_LOCK:
            try:
                raw = self._pdf.get_metadata_dict()
            except Exception:  # noqa: BLE001 - broken info dictionaries are common
                return {}
        return {k: str(v).strip() for k, v in raw.items() if v and str(v).strip()}

    def close(self) -> None:
        with PDF_LOCK:
            self._pdf.close()


def open_container(path: Path) -> ComicContainer:
    kind = detect_kind(path)
    cls = {
        "zip": ZipContainer,
        "rar": RarContainer,
        "7z": SevenZipContainer,
        "tar": TarContainer,
        "pdf": PdfContainer,
    }.get(kind)
    if cls is None:
        raise ArchiveError("Unsupported file format")
    return cls(path)


def rmtree_quiet(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)
