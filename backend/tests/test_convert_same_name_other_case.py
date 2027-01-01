"""CBR/CB7/CBT -> CBZ with members whose names differ only in case, on a disk that takes them for one name."""

import io
import tarfile
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from app.db import session_scope
from app.services import archive
from app.services.comicinfo_writer import WriteError, convert_to_cbz
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


def _page(shade: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 90), (shade, 20, 20)).save(buf, "JPEG", quality=90 if shade < 100 else 40)
    return buf.getvalue()


PAGES = {"Scans/01.jpg": _page(10), "Scans/01.JPG": _page(200), "scans/02.jpg": _page(60), "Scans/03.jpg": _page(90)}


def _tar(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w") as tf:
        for name, data in PAGES.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def _sevenzip(path: Path) -> Path:
    import py7zr

    path.parent.mkdir(parents=True, exist_ok=True)
    with py7zr.SevenZipFile(path, "w") as zf:
        for name, data in PAGES.items():
            zf.writestr(data, name)
    return path


def _one_name_for_both(folder: Path) -> None:
    """What such a disk holds after an unpacking: under either name the file written last."""
    last: dict[str, bytes] = {}
    files = [folder / name for name in PAGES if (folder / name).is_file()]
    for file in files:
        last[str(file).lower()] = file.read_bytes()
    for file in files:
        file.write_bytes(last[str(file).lower()])


@pytest.fixture
def folding_disk(monkeypatch):
    for kind in (archive.TarContainer, archive.SevenZipContainer):
        real = kind.extract_pages

        def extract(self, dest, names, *args, _real=real, **kwargs):
            _real(self, dest, names, *args, **kwargs)
            _one_name_for_both(Path(dest))

        monkeypatch.setattr(kind, "extract_pages", extract)


@pytest.mark.parametrize("make", [_tar, _sevenzip])
def test_no_page_is_lost_or_doubled(libs, folding_disk, make):  # noqa: F811
    suffix = ".cbt" if make is _tar else ".cb7"
    path = make(libs / "Comics" / f"Two Cases {suffix[1:]}" / f"Two Cases 001{suffix}")
    with session_scope() as db:
        comic = convert_to_cbz(db, import_file(db, path))
        with zipfile.ZipFile(comic.path) as zf:
            assert {name: zf.read(name) for name in zf.namelist() if name != "ComicInfo.xml"} == PAGES
        assert comic.page_count == 4
    assert not list(path.parent.glob(".rc-*"))


def test_a_page_that_comes_out_as_the_other_one_keeps_the_original(libs, monkeypatch):  # noqa: F811
    path = _sevenzip(libs / "Comics" / "Mixed Cases" / "Mixed Cases 001.cb7")
    before = path.read_bytes()
    real = archive.SevenZipContainer.extract_pages

    def extract(self, dest, names, *args, **kwargs):  # a tool that matches the names without their case
        real(self, dest, names, *args, **kwargs)
        for name in names:
            if name == "Scans/01.JPG" and ".rc-convert" in str(dest):
                (Path(dest) / name).write_bytes(PAGES["Scans/01.jpg"])

    monkeypatch.setattr(archive.SevenZipContainer, "extract_pages", extract)
    with session_scope() as db:
        comic = import_file(db, path)
        with pytest.raises(WriteError, match="upper and lower case"):
            convert_to_cbz(db, comic)
        assert comic.file_ext == ".cb7"
    assert path.read_bytes() == before and not list(path.parent.glob(".rc-*"))
