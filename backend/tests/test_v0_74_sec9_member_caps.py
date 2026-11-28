"""0.74, security hardening: an archive member's declared size is checked before it is read into memory
(ZipContainer.read, an EPUB's container.xml and OPF; generous caps), and a page above Pillow's bomb limit is a
per-file read error instead of a DecompressionBombError out of the caller."""

import io
import struct
import sys
import zipfile
import zlib
from pathlib import Path

import pytest
from PIL import Image

from app.services import archive, books, images, unreadable

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _png_header(width: int, height: int) -> bytes:
    """A PNG that claims width x height (Pillow reads the size from IHDR; nothing is decoded on open)."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b""))


def test_a_zip_member_above_the_cap_is_refused_before_reading(tmp_path, monkeypatch):
    cbz = tmp_path / "big.cbz"
    with zipfile.ZipFile(cbz, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("001.jpg", b"\0" * 4096)  # compresses to a few bytes: the declared size is what counts
        zf.writestr("002.jpg", b"\0" * 100)
    monkeypatch.setattr(archive, "MAX_PAGE_BYTES", 1024)
    read = []
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda self, n, pwd=None: read.append(n) or b"")
    with archive.open_container(cbz) as c:
        with pytest.raises(archive.ArchiveError, match="too large"):
            c.read("001.jpg")
        assert not read  # nothing was decompressed
        c.read("002.jpg")
        with pytest.raises(KeyError):  # a missing member: as before
            c.read("missing.jpg")


def test_the_real_caps_are_generous():
    assert archive.MAX_PAGE_BYTES == 300 * 1024 * 1024
    assert archive.MAX_XML_BYTES == 64 * 1024 * 1024


def test_an_epub_with_a_huge_container_or_opf_is_a_book_error(tmp_path, monkeypatch):
    epub = tmp_path / "book.epub"
    bookfiles.make_epub(epub, "Sec9 Novel", ["Sec9 Author"])
    assert books.read_epub(epub).title == "Sec9 Novel"
    monkeypatch.setattr(archive, "MAX_XML_BYTES", 10)
    with pytest.raises(books.BookError, match="too large"):
        books.read_epub(epub)


def test_a_page_above_the_pixel_limit_is_a_read_error_and_real_scans_open():
    assert images.PIXEL_LIMIT >= images.WEBP_MAX ** 2 and images.PIXEL_LIMIT >= 150_000_000
    big = _png_header(18000, 17500)  # 315 MP: a broken or hostile file
    with pytest.raises(images.ImageTooLarge) as info:
        images.open_image(big)
    assert isinstance(info.value, OSError) and unreadable.is_read_error(info.value)
    with pytest.raises(OSError):
        images.thumbnail(big, 300)
    assert unreadable.is_read_error(Image.DecompressionBombError("x"))
    # a huge real double-page scan (150-270 MP) passes the limit (only a warning; the header is all this test has)
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", Image.DecompressionBombWarning)
        assert Image.open(io.BytesIO(_png_header(16383, 16383))).size == (16383, 16383)
        assert Image.open(io.BytesIO(_png_header(12500, 12000))).size == (12500, 12000)
