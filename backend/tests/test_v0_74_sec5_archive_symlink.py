"""0.74, security hardening: a CBR whose page is a symlink member (``rar a -ol``) must never make the reader serve
the link TARGET's bytes (any file the app can read). Symlink members are left out of the page lists, extracted
members must be regular files inside the output folder (lstat), and the unrar fallback is as strict."""

import io
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from app.services import archive

pytestmark = pytest.mark.skipif(shutil.which("rar") is None, reason="needs the rar tool to make a symlink member")


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(buf, "PNG")
    return buf.getvalue()


def _evil_cbr(tmp_path: Path) -> tuple[Path, bytes]:
    """001.png a real page, 002.png a symlink to a secret file whose size equals the link's listed size."""
    folder = tmp_path / "src"
    folder.mkdir()
    (folder / "001.png").write_bytes(_png())
    secret_dir = tmp_path / "s"
    secret_dir.mkdir()
    target = secret_dir / "x"
    secret = b"Z" * len(str(target))  # stat() of the link then shows exactly the size the archive lists for it
    target.write_bytes(secret)
    os.symlink(target, folder / "002.png")
    cbr = tmp_path / "evil.cbr"
    subprocess.run(["rar", "a", "-ol", "-idq", str(cbr), "001.png", "002.png"], cwd=folder, check=True)
    return cbr, secret


@pytest.fixture(params=["bsdtar", "unrar"])
def tool(request, monkeypatch):
    """Both extraction paths: bsdtar first (the default), and the unrar fallback alone."""
    if request.param == "bsdtar":
        if not archive.BSDTAR:
            pytest.skip("bsdtar missing")
    else:
        if not archive.UNRAR:
            pytest.skip("unrar missing")
        monkeypatch.setattr(archive, "BSDTAR", None)
    archive._BSDTAR_FAILED.clear()
    return request.param


def test_a_symlink_member_is_no_page_and_never_reads_its_target(tmp_path, tool):
    cbr, secret = _evil_cbr(tmp_path)
    with archive.open_container(cbr) as c:
        assert c.page_names() == ["001.png"]
        assert "002.png" not in c.all_names()
        dest = tmp_path / "out"
        c.extract_pages(dest, ["001.png", "002.png"])
        assert (dest / "001.png").read_bytes() == _png()
        assert not (dest / "002.png").exists() or (dest / "002.png").read_bytes() != secret
        with pytest.raises(archive.ArchiveError):
            c.read("002.png")
        got = c.read_many(["001.png", "002.png"])
        assert got.get("002.png") != secret and got["001.png"] == _png()


def test_check_extracted_refuses_a_link_or_a_folder_in_place_of_a_page(tmp_path):
    cbr, secret = _evil_cbr(tmp_path)
    with archive.open_container(cbr) as c:
        dest = tmp_path / "out"
        dest.mkdir()
        os.symlink(tmp_path / "s" / "x", dest / "002.png")  # as an extractor would have left it
        with pytest.raises(archive.ArchiveError):
            c._check_extracted(dest, ["002.png"])
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        (outside / "001.png").write_bytes(_png())
        os.symlink(outside, dest / "sub")  # a linked folder: the page would be outside the output folder
        with pytest.raises(archive.ArchiveError):
            c._check_extracted(dest, ["sub/001.png"])
