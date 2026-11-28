"""0.53: oversized pages and RAR archives bsdtar cannot read.

D) "encoding error 5: Image size exceeds WebP limit of 16383 pixels": every WebP the app writes goes through
``images.webp_bytes``, which scales a side over WEBP_MAX down first; a PDF of tall/wide pages and a CBZ with a
20000 px page are read whole (page count, cover).
E) "RAR extraction failed: bsdtar: RAR solid archive support unavailable" / "Prefix found": every RAR read (single
member, several members of a solid archive, the reader's extraction) falls back to unrar; unrar is found under
Debian's "unrar-nonfree" name too. With a real ``rar``/``unrar`` installed the fallback reads a real solid RAR
behind a bsdtar that refuses it; without them that test is skipped and the mocked tests still run.
Plus the one-time ``read_retry`` of files listed for these reasons."""

import io
import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select

from app import jobs, main, settings_store
from app.db import session_scope
from app.models import Comic
from app.services import archive, images, pages
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)


def _png(size) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, "PNG")
    return buf.getvalue()


def test_webp_bytes_scales_an_oversized_image_down():
    for size in ((20000, 30), (30, 20000), (16384, 16384)):
        data = images.webp_bytes(Image.new("RGB", size))
        w, h = Image.open(io.BytesIO(data)).size
        assert max(w, h) <= images.WEBP_MAX
    assert Image.open(io.BytesIO(images.thumbnail(_png((40, 20000)), 480))).size[1] <= images.WEBP_MAX


def test_oversized_pages_are_read_whole(libs):  # noqa: F811
    folder = libs / "Dump" / "Zz053 Oversized"
    folder.mkdir(parents=True, exist_ok=True)
    pdf = folder / "Zz053 Tall Tiny Town 001.pdf"
    tall = [Image.new("RGB", (16, 2000), "white") for _ in range(3)]
    tall[0].save(pdf, "PDF", save_all=True, append_images=tall[1:], resolution=72 / 40)  # 640 x 80000 pt pages
    cbz = folder / "Zz053 Tall Strip 001.cbz"
    with zipfile.ZipFile(cbz, "w") as zf:
        zf.writestr("001.png", _png((600, 20000)))
        zf.writestr("002.png", _png((600, 800)))
    with session_scope() as db:
        for path, count in ((pdf, 3), (cbz, 2)):
            comic = import_file(db, path)
            assert comic.page_count == count and comic.error is None and comic.read_stamp is None
            w, h = Image.open(io.BytesIO(pages.cover_bytes(comic))).size
            assert max(w, h) <= images.WEBP_MAX
            db.delete(comic)


def test_unrar_is_found_under_its_debian_name(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/unrar-nonfree" if name == "unrar-nonfree" else None)
    assert archive.find_unrar() == "/usr/bin/unrar-nonfree"
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(os.path, "isfile", lambda p: False)
    assert archive.find_unrar() is None


def _refusing_bsdtar(tmp_path: Path, message: str) -> str:
    script = tmp_path / "bsdtar"
    script.write_text(f"#!/bin/sh\necho 'bsdtar: {message}' >&2\nexit 1\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


@pytest.mark.skipif(not (shutil.which("rar") and archive.find_unrar()), reason="needs rar and unrar installed")
@pytest.mark.parametrize("message", ["RAR solid archive support unavailable",
                                     "Zqsquad 1-6zz.JPG: Prefix found: Invalid or incomplete multibyte"])
def test_every_rar_read_falls_back_to_unrar(tmp_path, monkeypatch, message):
    src = tmp_path / "src"
    src.mkdir()
    for i in range(1, 5):
        Image.new("RGB", (60, 90), (i * 50, 0, 0)).save(src / f"{i:03d}.jpg")
    cbr = tmp_path / "Zz053 Solid 016.cbr"
    subprocess.run(["rar", "a", "-s", "-inul", "-ep", str(cbr), *sorted(map(str, src.glob("*.jpg")))], check=True)
    monkeypatch.setattr(archive, "BSDTAR", _refusing_bsdtar(tmp_path, message))
    monkeypatch.setattr(archive, "UNRAR", archive.find_unrar())
    archive._BSDTAR_FAILED.clear()
    want = (src / "003.jpg").read_bytes()
    with archive.open_container(cbr) as c:  # one member (the reader, a cover)
        assert c.read("003.jpg") == want
    archive._BSDTAR_FAILED.clear()
    with archive.open_container(cbr) as c:  # several members of a solid archive (language detection, OCR)
        assert c.read_many(["001.jpg", "003.jpg"])["003.jpg"] == want
    archive._BSDTAR_FAILED.clear()
    with archive.open_container(cbr) as c:  # the reader's extraction
        c.extract_pages(tmp_path / "out", ["002.jpg", "004.jpg"])
        assert (tmp_path / "out" / "004.jpg").read_bytes() == (src / "004.jpg").read_bytes()


def test_language_detection_reads_through_the_fallback(tmp_path, monkeypatch):
    """Mocked: bsdtar refuses, the unrar step answers (no RAR tool needed): read_pages_direct, the path of the
    language detection, gets the pages."""
    calls = []

    class FakeRar(archive.RarContainer):
        def __init__(self, path):
            self.path = path

        def all_names(self):
            return ["001.jpg", "002.jpg", "003.jpg"]

        def _extract_with_bsdtar(self, dest, names):
            calls.append("bsdtar")
            raise archive.ArchiveError("RAR extraction failed: bsdtar: RAR solid archive support unavailable")

        def _extract_with_unrar(self, dest, names):
            calls.append("unrar")
            for n in names:
                (dest / n).write_bytes(b"page " + n.encode())

        def _check_extracted(self, dest, names):
            pass

        def close(self):
            pass

    monkeypatch.setattr(archive, "BSDTAR", "/usr/bin/bsdtar")
    monkeypatch.setattr(archive, "UNRAR", "/usr/bin/unrar")
    monkeypatch.setattr(pages, "open_container", lambda path: FakeRar(path))
    monkeypatch.setattr(pages, "is_cached", lambda comic: False)
    monkeypatch.setattr(pages, "page_names", lambda comic: ["001.jpg", "002.jpg", "003.jpg"])
    archive._BSDTAR_FAILED.clear()
    comic = Comic(id=1, path=str(tmp_path / "Zz053 Bounty.cbr"), file_ext=".cbr")
    out = pages.read_pages_direct(comic, [0, 2])
    assert [d for d, _ in out] == [b"page 001.jpg", b"page 003.jpg"] and calls == ["bsdtar", "unrar"]


def test_fixed_read_failures_are_read_again_once(libs, monkeypatch, tmp_path):  # noqa: F811
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, params=None, **k: queued.append((t, params)))
    with session_scope() as db:
        lib_id = db.scalar(select(Comic.library_id).limit(1)) or 1
        rows = []
        for i, (reason, message) in enumerate((("too_large", "encoding error 5: Image size exceeds WebP limit"),
                                               ("other", "RAR extraction failed: bsdtar: RAR solid archive support "
                                                         "unavailable"),
                                               ("rar_damaged", "CRC error"))):
            c = Comic(path=str(tmp_path / f"zz053-{i}.cbr"), library_id=lib_id, file_name=f"zz053-{i}.cbr",
                      file_ext=".cbr", read_stamp="1:1", read_reason=reason, read_message=message)
            db.add(c)
            rows.append(c)
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [d for d in done if d != "unreadable_053"])
        db.flush()
        ids = [c.id for c in rows]
    try:
        main._retry_fixed_unreadable_once()
        assert queued and queued[0][0] == "read_retry"
        assert set(ids[:2]) <= set(queued[0][1]["comic_ids"]) and ids[2] not in queued[0][1]["comic_ids"]
        queued.clear()
        main._retry_fixed_unreadable_once()
        assert not queued  # once
    finally:
        with session_scope() as db:
            for cid in ids:
                db.delete(db.get(Comic, cid))


# --- 0.53 (unrar IS found, yet bsdtar's reason was logged; PDFs kept page_count 1) ---------

@pytest.mark.skipif(not (shutil.which("rar") and archive.find_unrar()), reason="needs rar and unrar installed")
def test_a_name_unrar_does_not_match_is_found_by_content(tmp_path, monkeypatch):
    """bsdtar refuses ("Prefix found"), unrar's list extraction gives nothing under rarfile's name (a RAR4 name in an
    old code page): the whole archive is extracted and the member found by its size and CRC."""
    src = tmp_path / "src"
    src.mkdir()
    for i in range(1, 4):
        Image.new("RGB", (60, 90), (i * 70, 0, 0)).save(src / f"{i:03d}.jpg")
    cbr = tmp_path / "Zz053 Zqsquad 1-6.cbr"
    subprocess.run(["rar", "a", "-s", "-inul", "-ep", str(cbr), *sorted(map(str, src.glob("*.jpg")))], check=True)
    monkeypatch.setattr(archive, "BSDTAR", _refusing_bsdtar(tmp_path, "Zqsquad 1-6zz.JPG: Prefix found: Invalid or "
                                                                       "incomplete multibyte or wide character"))
    monkeypatch.setattr(archive, "UNRAR", archive.find_unrar())
    real = archive.RarContainer._extract_with_unrar

    def by_list_finds_nothing(self, dest, names):
        if names:  # unrar matched none of the names it was given
            dest.mkdir(parents=True, exist_ok=True)
            return None
        return real(self, dest, names)

    monkeypatch.setattr(archive.RarContainer, "_extract_with_unrar", by_list_finds_nothing)
    monkeypatch.setattr(archive.RarContainer, "_unrar_read",
                        lambda self, name: (_ for _ in ()).throw(archive.ArchiveError("RAR extraction failed (unrar): 10")))
    archive._BSDTAR_FAILED.clear()
    with archive.open_container(cbr) as c:
        assert c.read("002.jpg") == (src / "002.jpg").read_bytes()
        out = tmp_path / "out"
        out.mkdir()
        c.extract_pages(out, ["001.jpg", "003.jpg"])
        assert (out / "003.jpg").read_bytes() == (src / "003.jpg").read_bytes()
        assert not [p for p in out.iterdir() if p.name.startswith(".rc-unrar-")]  # the whole copy is gone


def test_when_unrar_fails_too_the_error_says_both(tmp_path, monkeypatch):
    class FakeRar(archive.RarContainer):
        def __init__(self, path):
            self.path = path
            self._rf = type("RF", (), {"infolist": lambda s: []})()

        def _extract_with_bsdtar(self, dest, names):
            raise archive.ArchiveError("RAR extraction failed: bsdtar: RAR solid archive support unavailable")

        def _extract_with_unrar(self, dest, names):
            raise archive.ArchiveError("RAR extraction failed (unrar): Unsupported compression method")

    monkeypatch.setattr(archive, "BSDTAR", "/usr/bin/bsdtar")
    monkeypatch.setattr(archive, "UNRAR", "/usr/bin/unrar")
    archive._BSDTAR_FAILED.clear()
    with pytest.raises(archive.ArchiveError) as err:
        FakeRar(tmp_path / "Zz053 Duskwatch Comics 016.cbr").extract_pages(tmp_path, ["001.jpg"])
    text = str(err.value)
    assert "bsdtar: RAR solid archive support unavailable" in text and "unrar: Unsupported compression method" in text


def test_one_page_pdfs_are_counted_again(libs, monkeypatch, tmp_path):  # noqa: F811
    """A PDF stored with page_count 1 that has more pages is read again whole; one that really has one stays."""
    folder = libs / "Dump" / "Zz053 Recount"
    folder.mkdir(parents=True, exist_ok=True)
    many, one = folder / "Zz053 Leafy Tiny Town 001.pdf", folder / "Zz053 One Pager.pdf"
    pagesets = {many: 3, one: 1}
    for path, n in pagesets.items():
        imgs = [Image.new("RGB", (40, 60), "white") for _ in range(n)]
        imgs[0].save(path, "PDF", save_all=True, append_images=imgs[1:])
    with session_scope() as db:
        ids = []
        for path in pagesets:
            c = import_file(db, path)
            c.page_count = 1  # as an older version kept it
            ids.append(c.id)
        db.commit()
    queued = []
    monkeypatch.setattr(jobs, "enqueue", lambda t, params=None, **k: queued.append((t, params)))
    with session_scope() as db:
        done = settings_store.get_setting(db, "_startup_passes_done") or []
        settings_store.set_setting(db, "_startup_passes_done", [d for d in done if d != "unreadable_053"])
    main._retry_fixed_unreadable_once()
    recount = [p for t, p in queued if t == "pdf_recount"]
    assert recount and set(ids) <= set(recount[0]["comic_ids"])
    out = jobs.HANDLERS["pdf_recount"](type("C", (), {"update": lambda s, **k: None, "fail_item": lambda s, *a: None,
                                                       "tally": None})(), {"comic_ids": ids})
    assert "1 had more pages" in out and "1 really have one" in out
    with session_scope() as db:
        assert [db.get(Comic, i).page_count for i in ids] == [3, 1]
        for i in ids:
            db.delete(db.get(Comic, i))
