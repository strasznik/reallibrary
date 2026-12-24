"""Unpacking a whole RAR or 7z writes to disk in one pass: the sizes its listing declares are checked before that."""

import errno
import io
from types import SimpleNamespace

import py7zr
import pytest
from PIL import Image

from app.services import archive
from tests.rar_files import write_rar


def _png(side: int) -> bytes:
    buf = io.BytesIO()
    Image.effect_noise((side, side), 90).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture(params=["rar", "7z"])
def solid(request, tmp_path):
    """An archive with a small page, a large page and a large text file; (path, their sizes)."""
    members = {"001.png": _png(8), "002.png": _png(120), "notes.txt": b"n" * 30_000}
    if request.param == "rar":
        if not (archive.BSDTAR or archive.UNRAR):
            pytest.skip("needs bsdtar or unrar to read the file")
        path = write_rar(tmp_path / "book.cbr", members)
    else:
        path = tmp_path / "book.cb7"
        with py7zr.SevenZipFile(path, "w") as zf:
            for name, data in members.items():
                zf.writestr(data, name)
    return path, {n: len(d) for n, d in members.items()}


def test_a_page_over_the_limit_is_refused_before_anything_is_written(solid, tmp_path, monkeypatch):
    path, sizes = solid
    monkeypatch.setattr(archive, "MAX_PAGE_BYTES", sizes["002.png"] - 1)
    out = tmp_path / "out"
    with archive.open_container(path) as c:
        with pytest.raises(archive.ArchiveError, match="too large"):
            c.extract_pages(out, ["001.png", "002.png"])
        assert not out.exists() or not list(out.iterdir())
        c.extract_pages(out, ["001.png", "notes.txt"])  # the limit is for pages, as in read()
        assert (out / "001.png").stat().st_size == sizes["001.png"]


def test_the_whole_archive_has_a_limit_and_must_fit_on_the_disk(solid, tmp_path, monkeypatch):
    path, sizes = solid
    out = tmp_path / "out"
    total = sum(sizes.values())
    with archive.open_container(path) as c:
        with monkeypatch.context() as mp:
            mp.setattr(archive, "MAX_EXTRACT_BYTES", total - 1)
            with pytest.raises(archive.ArchiveError, match="too large"):
                c.extract_pages(out, list(sizes))
        with monkeypatch.context() as mp:
            mp.setattr(archive.shutil, "disk_usage", lambda p: SimpleNamespace(free=total - 1))
            with pytest.raises(OSError) as full:  # the machine's problem: never counted as an unreadable file
                c.extract_pages(out, list(sizes))
            assert full.value.errno == errno.ENOSPC
        assert not out.exists() or not list(out.iterdir())
        c.extract_pages(out, list(sizes))
        assert {p.name: p.stat().st_size for p in out.iterdir()} == sizes
