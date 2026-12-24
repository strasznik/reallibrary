"""One damaged page never makes the whole file unreadable: the reader gets the other pages, the jobs choose others, and
the file is listed as damaged in part with the page numbers."""

import io
import json
import os
import shutil
import subprocess
import time
import zipfile

import py7zr
import pytest
from PIL import Image

from app import jobs
from app.api import admin
from app.db import session_scope
from app.models import Comic
from app.services import archive, comicinfo_writer, images, offline, pages, previews, unreadable
from tests.test_file_versions import client  # noqa: F401 (fixture)
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)
from tests.test_unreadable import Ctx

RAR = shutil.which("rar")


@pytest.fixture(autouse=True)
def _leave_nothing(libs):  # noqa: F811
    yield
    unreadable.flush()
    with session_scope() as db:
        for c in db.query(Comic).filter(Comic.path.like(f"{libs}/%/Damaged/%")):
            c.missing = True
    for folder in libs.glob("*/Damaged"):
        shutil.rmtree(folder, ignore_errors=True)


def _page(n):
    out = io.BytesIO()
    noise = Image.effect_noise((120, 180), 60 + n).convert("RGB")
    noise.save(out, "JPEG", quality=90, comment=f"page {n} {time.time_ns()}".encode())
    return out.getvalue()


def _hurt(path, page):
    """Flips bytes in the middle of a stored page: its checksum no longer fits."""
    data = bytearray(path.read_bytes())
    at = data.index(page[40:200]) + len(page) // 2
    data[at:at + 8] = bytes(b ^ 0xFF for b in data[at:at + 8])
    path.write_bytes(data)


def _old(path):
    then = time.time() - 3600
    os.utime(path, (then, then))
    return path


def _cbz(path, count=12, hurt=(), instead=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    made = [(instead or {}).get(n) or _page(n) for n in range(count)]
    with zipfile.ZipFile(path, "w") as zf:
        for n, data in enumerate(made):
            zf.writestr(f"p{n:03}.jpg", data)
    for n in hurt:
        _hurt(path, made[n])
    return _old(path)


def _packed(path, count, tmp_path):
    """A CBR or CB7 of ``count`` pages with a few bytes in its middle damaged."""
    path.parent.mkdir(parents=True, exist_ok=True)
    source = tmp_path / "pages"
    source.mkdir()
    made = [_page(n) for n in range(count)]
    for n, data in enumerate(made):
        (source / f"p{n:03}.jpg").write_bytes(data)
    if path.suffix == ".cbr":
        subprocess.run([RAR, "a", "-m3", "-ep", "-idq", str(path), *sorted(map(str, source.iterdir()))], check=True)
    else:
        with py7zr.SevenZipFile(path, "w") as zf:
            for file in sorted(source.iterdir()):
                zf.write(file, file.name)
    data = bytearray(path.read_bytes())
    at = len(data) // 2
    data[at:at + 8] = bytes(b ^ 0xFF for b in data[at:at + 8])
    path.write_bytes(data)
    return _old(path)


def _imported(path):
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.error is None and comic.read_stamp is None
        return comic.id


def _listed(cid):
    with session_scope() as db:
        return next((i for i in admin.unreadable_files(db=db, user=None)["items"] if i["id"] == cid), None)


def _known(cid):
    unreadable.flush()
    with session_scope() as db:
        return unreadable.damaged_pages(db.get(Comic, cid))


def _ready(client, cid):  # noqa: F811
    for _ in range(100):
        answer = client.get(f"/api/comics/{cid}/prepare").json()
        if answer["state"] != "extracting":
            return answer
        time.sleep(0.05)
    raise AssertionError("not extracted")


def test_the_reader_gets_every_page_but_the_damaged_ones(client, libs):  # noqa: F811
    cid = _imported(_cbz(libs / "Comics" / "Damaged" / "One Bad Page 001 (2020).cbz", hurt=[4],
                         instead={7: b"no picture at all " * 20}))
    assert _ready(client, cid)["state"] == "ready"
    codes = [client.get(f"/api/comics/{cid}/pages/{n}").status_code for n in range(12)]
    assert codes == [200] * 4 + [422] + [200] * 2 + [422] + [200] * 4
    assert client.get(f"/api/comics/{cid}/pages/4").json()["detail"] == "This page is damaged"
    assert client.get(f"/api/comics/{cid}/thumbs/4").status_code == 422
    assert _known(cid) == [4, 7]
    row = _listed(cid)
    assert (row["reason"], row["pages"], row["where"]) == ("partly", [5, 8], None)
    assert row["first_seen"] and row["last_tried"]


def test_no_job_treats_it_as_unreadable(client, libs, monkeypatch):  # noqa: F811
    path = _cbz(libs / "Comics" / "Damaged" / "Still Read 002 (2020).cbz")
    cid = _imported(path)
    with session_scope() as db:
        picks = previews.preview_pages(db.get(Comic, cid))
    made = _cbz(path, hurt=picks[:2])
    cid = _imported(made)
    jobs.HANDLERS["page_previews"](Ctx(), {"comic_ids": [cid]})
    assert _known(cid) == sorted(picks[:2])
    with session_scope() as db:
        comic = db.get(Comic, cid)
        shown = previews.stored(comic)
        assert len(shown) == 3 and not set(shown) & set(picks[:2])
        assert db.query(Comic).filter(Comic.id == cid, *unreadable.readable()).count() == 1
        comic.language = None
    seen = []
    monkeypatch.setattr("app.services.language.from_page_images", lambda data: seen.extend(data) or "en")
    jobs.HANDLERS["detect_language"](Ctx(), {"comic_ids": [cid]})
    assert len(seen) == 2 and all(data[:2] == b"\xff\xd8" for data in seen)


def test_a_damaged_cover_page_shows_the_next_one(libs):  # noqa: F811
    for name, options in (("Bad Cover 003 (2020).cbz", {"hurt": [0]}),
                          ("Cut Cover 004 (2020).cbz", {"instead": {0: _page(0)[:900]}}),
                          ("No Cover 005 (2020).cbz", {"instead": {0: b"no picture at all " * 20}})):
        cid = _imported(_cbz(libs / "Comics" / "Damaged" / name, **options))
        with session_scope() as db:
            comic = db.get(Comic, cid)
            assert comic.page_count == 12 and comic.cover_page == 0, name
            assert images.open_image(pages.cover_bytes(comic)).size[1] > 0
        assert _known(cid) == [0], name


@pytest.mark.parametrize("ext", [pytest.param("cbr", marks=pytest.mark.skipif(not RAR, reason="needs rar")), "cb7"])
def test_the_other_pages_of_a_solid_archive_come_out(client, libs, tmp_path, ext):  # noqa: F811
    path = _packed(libs / "Comics" / "Damaged" / f"Solid 006 (2020).{ext}", 8, tmp_path)
    cid = _imported(path)
    assert _ready(client, cid)["state"] == "ready"
    codes = [client.get(f"/api/comics/{cid}/pages/{n}").status_code for n in range(8)]
    bad = [n for n, code in enumerate(codes) if code == 422]
    # a 7z is one stream: nothing after the damage can be unpacked
    assert bad == ([bad[0]] if ext == "cbr" else list(range(bad[0], 8))) and bad[0] > 0
    assert codes.count(200) == 8 - len(bad) and _known(cid) == bad
    # a conversion copies every page or none
    with archive.open_container(path) as container, pytest.raises(archive.ArchiveError):
        container.extract_pages(tmp_path / "strict", container.page_names())


def test_a_downloaded_copy_keeps_the_place_of_a_damaged_page(client, libs, tmp_path):  # noqa: F811
    if not RAR:
        pytest.skip("needs rar")
    cid = _imported(_packed(libs / "Comics" / "Damaged" / "Bundle 007 (2020).cbr", 6, tmp_path))
    for _ in range(100):
        manifest = client.get(f"/api/comics/{cid}/offline").json()
        if manifest["state"] != "preparing":
            break
        time.sleep(0.05)
    assert manifest["state"] == "ready" and len(manifest["pages"]) == 6
    assert [n for n, page in enumerate(manifest["pages"]) if not page["size"]] == _known(cid) != []
    with session_scope() as db, zipfile.ZipFile(offline.bundle_path(db.get(Comic, cid))) as zf:
        assert zf.testzip() is None and len(zf.namelist()) == 6


def test_a_file_without_a_good_page_is_unreadable(client, libs):  # noqa: F811
    path = _cbz(libs / "Comics" / "Damaged" / "Nothing Left 008 (2020).cbz", count=3)
    cid = _imported(path)
    kept = path.stat()
    path = _cbz(path, count=3, hurt=[0, 1, 2])
    with session_scope() as db:  # (the scanner's cover came from the good file)
        comic = db.get(Comic, cid)
        comic.file_mtime, comic.file_size = path.stat().st_mtime, kept.st_size
    assert _ready(client, cid)["state"] == "error"
    unreadable.flush()
    row = _listed(cid)
    assert row["reason"] != "partly" and row["pages"] == []


def test_try_again_reads_every_page_and_a_mended_file_leaves_the_list(client, libs, monkeypatch):  # noqa: F811
    followed = []
    monkeypatch.setattr(jobs, "_follow_up", lambda *a, **k: followed.append(1))
    path = _cbz(libs / "Comics" / "Damaged" / "Mended 009 (2020).cbz", hurt=[3], instead={8: _page(8)[:700]})
    cid = _imported(path)
    with session_scope() as db:  # as an earlier version listed it: the whole file
        unreadable.record(db.get(Comic, cid), archive.ArchiveError("cannot identify image file"), where="previews")
    ctx = Ctx()
    jobs.HANDLERS["read_retry"](ctx, {"comic_ids": [cid]})
    assert _listed(cid)["reason"] == "partly" and 4 in _listed(cid)["pages"]
    assert ctx.failed and followed
    with session_scope() as db:
        assert db.get(Comic, cid).read_stamp is None
    _cbz(path)
    jobs.HANDLERS["read_retry"](Ctx(), {"comic_ids": [cid]})
    assert _listed(cid) is None


def test_what_is_known_belongs_to_one_version_of_the_file(libs):  # noqa: F811
    path = _cbz(libs / "Comics" / "Damaged" / "Versions 010 (2020).cbz", instead={5: b"no picture at all " * 20})
    cid = _imported(path)
    with session_scope() as db:
        comic = db.get(Comic, cid)
        unreadable.record(comic, archive.DamagedPages([5]), where=unreadable.READER)
        unreadable.record(comic, archive.DamagedPages([2]), where=unreadable.READER)
        assert unreadable.damaged_pages(comic) == [2, 5]
        first = json.loads(comic.damaged_pages)["first_seen"]
        # the app writes ComicInfo.xml into it: the pages are the same
        assert comicinfo_writer.write_into_cbz(comic) == "written"
        assert unreadable.damaged_pages(comic) == [2, 5]
        assert json.loads(comic.damaged_pages)["first_seen"] == first
    _cbz(path)  # another file under the same name
    assert _imported(path) == cid
    assert _known(cid) == []


def test_a_page_pdfium_cannot_draw(client, libs, monkeypatch):  # noqa: F811
    from pypdfium2 import PdfiumError

    path = libs / "Comics" / "Damaged" / "Paper 011 (2020).pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    sheets = [Image.new("RGB", (200, 300), (n * 40, 90, 90)) for n in range(4)]
    sheets[0].save(path, "PDF", save_all=True, append_images=sheets[1:])
    cid = _imported(_old(path))
    draw = archive.PdfContainer.render

    def failing(self, index, *args, **kwargs):
        if index == 2:
            raise PdfiumError("Failed to load page.")
        return draw(self, index, *args, **kwargs)

    monkeypatch.setattr(archive.PdfContainer, "render", failing)
    assert [client.get(f"/api/comics/{cid}/pages/{n}").status_code for n in range(4)] == [200, 200, 422, 200]
    assert _known(cid) == [2]
