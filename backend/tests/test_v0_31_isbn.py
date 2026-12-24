"""ISBNs read from the files (no online lookup), checksum-verified and stored as ISBN-13,
shown and editable, kept in the sidecar, searchable, in OPDS; the AI may only pick one the app found in the file."""

import io
import json
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from PIL import Image
from sqlalchemy import select

from app import jobs
from app.db import session_scope
from app.main import app
from app.models import Comic, Library
from app.services import ai_fill, isbn, scanner, sidecar
from app.services.books import normalize_isbn, read_book
from app.services.comicinfo import parse_comicinfo
from tests.test_delete_tag import _client
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles

H = {"X-Requested-With": "RealLibrary"}
PRINT = "9780000000118"  # valid ISBN-13
EBOOK = "9780306406157"  # = ISBN-10 0-306-40615-2
TEN = "0-306-40615-2"


class Ctx:
    job_id = 0

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        pass


def _epub(path: Path, identifiers: list[str], pages: dict[str, str] | None = None) -> Path:
    """An EPUB whose OPF holds ``identifiers`` (raw XML) and extra spine pages {name: text}."""
    bookfiles.make_epub(path, "A Book", ["Ann Writer"], cover=False)
    with zipfile.ZipFile(path) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    opf = members["OEBPS/content.opf"].decode()
    opf = opf.replace("</metadata>", "".join(identifiers) + "</metadata>")
    for name, text in (pages or {}).items():
        members[f"OEBPS/{name}"] = (f'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><body>'
                                    f"<p>{text}</p></body></html>").encode()
        opf = opf.replace("</manifest>", f'<item id="{name}" href="{name}" media-type="application/xhtml+xml"/>'
                                         "</manifest>")
        opf = opf.replace("<spine>", f'<spine><itemref idref="{name}"/>')
    members["OEBPS/content.opf"] = opf.encode()
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), members.pop("mimetype"), compress_type=zipfile.ZIP_STORED)
        for name, data in members.items():
            zf.writestr(name, data)
    return path


def _pdf_with_text(path: Path, lines_per_page: list[list[str]], keywords: str = "") -> Path:
    """A tiny PDF with a real text layer (Helvetica), one page per list of lines."""
    objs: list[bytes] = []
    n = len(lines_per_page)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    font_id = 3 + 2 * n
    for i, lines in enumerate(lines_per_page):
        text = "BT /F1 12 Tf 20 700 Td " + " ".join(f"({ln}) Tj 0 -16 Td" for ln in lines) + " ET"
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 800] /Contents {4 + 2 * i} 0 R "
                    f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode())
        objs.append(f"<< /Length {len(text)} >>\nstream\n{text}\nendstream".encode())
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    objs.append(f"<< /Title (A PDF book) /Keywords ({keywords}) >>".encode())
    info_id = len(objs)
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info {info_id} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out.getvalue())
    return path


def _cbz(path: Path, comicinfo: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        for i in range(3):
            buf = io.BytesIO()
            Image.new("RGB", (60, 90), (i * 40, 20, 20)).save(buf, "JPEG", comment=str(path).encode())
            zf.writestr(f"{i:03d}.jpg", buf.getvalue())
        if comicinfo:
            zf.writestr("ComicInfo.xml", comicinfo)
    return path


def _comics_lib(db) -> Library:
    return db.scalar(select(Library).where(Library.kind == "comic", Library.is_dump.is_(False)))


# --- reading ------------------------------------------------------------------------------------------------------

def test_checksum_and_isbn10_to_isbn13():
    assert normalize_isbn(TEN) == EBOOK
    assert normalize_isbn("978-0-0000-0011-0") is None  # wrong check digit
    assert isbn.find_all("ISBN 978-0-0000-0011-0, ISBN 0-306-40615-3") == []  # both invalid: nothing kept
    assert isbn.find_all("Wydanie I. ISBN: 0-306-40615-2 2005, druk") == [EBOOK]  # a year after it does not spoil it
    assert isbn.find_all(f"e-ISBN 978-0-0000-0011-8 ISBN (print) {TEN}") == [PRINT, EBOOK]
    assert isbn.find_all("tel. 0306406152") == []  # an unlabelled 10-digit number is never taken


def test_opf_identifier_variants(tmp_path):
    cases = [
        ([f'<dc:identifier opf:scheme="ISBN">{TEN}</dc:identifier>'], [EBOOK]),
        ([f"<dc:identifier>urn:isbn:{PRINT}</dc:identifier>"], [PRINT]),
        ([f"<dc:identifier>{PRINT}</dc:identifier>"], [PRINT]),
        ([f'<dc:identifier id="i2">{PRINT}</dc:identifier>',
          '<meta refines="#i2" property="identifier-type" scheme="onix:codelist5">15</meta>'], [PRINT]),
        # a print ISBN and the e-book's: the first is the book's, the other an alternate; a wrong one is dropped
        ([f'<dc:identifier opf:scheme="ISBN">{PRINT}</dc:identifier>',
          '<dc:identifier opf:scheme="ISBN">978-0-0000-0011-0</dc:identifier>',
          f"<dc:identifier>urn:isbn:{EBOOK}</dc:identifier>"], [PRINT, EBOOK]),
    ]
    for i, (idents, expected) in enumerate(cases):
        info = read_book(_epub(tmp_path / f"b{i}.epub", idents))
        assert info.isbns == expected, idents


def test_epub_copyright_page_when_no_identifier(tmp_path):
    path = _epub(tmp_path / "c.epub", [], {"copyright.xhtml": f"Copyright 2020. ISBN {TEN} Printed in Poland"})
    info = read_book(path)
    assert info.isbns == []
    assert isbn.book_candidates(".epub", info, None) == [(EBOOK, "epub")]


def test_pdf_text_isbn10_becomes_isbn13(tmp_path):
    path = _pdf_with_text(tmp_path / "p.pdf", [["Title page"], ["Some text"], ["Wydawca: X", f"ISBN {TEN}"]])
    meta, printed = isbn.pdf(path)
    assert (meta, printed.isbns) == ([], (EBOOK,))
    path2 = _pdf_with_text(tmp_path / "k.pdf", [["nothing here"]], keywords=f"ISBN {PRINT}")
    meta, printed = isbn.pdf(path2)
    assert (meta, printed.isbns) == ([PRINT], ())


def test_comicinfo_gtin_and_notes():
    info = parse_comicinfo(f"<ComicInfo><GTIN>{PRINT}</GTIN><Notes>ISBN {TEN}</Notes></ComicInfo>".encode())
    assert isbn.comicinfo(info) == [PRINT, EBOOK]
    upc = parse_comicinfo(b"<ComicInfo><GTIN>71234500001200111</GTIN></ComicInfo>")  # a single issue's UPC
    assert isbn.comicinfo(upc) == []


def test_scan_reads_comicinfo_gtin_into_the_comic_and_its_sidecar(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        path = _cbz(Path(lib.path) / "Saga" / "Saga v01 (2012) (TPB).cbz",
                    f"<ComicInfo><Series>Saga</Series><Format>TPB</Format><GTIN>{PRINT}</GTIN></ComicInfo>")
        comic = import_file(db, path)
        assert (comic.isbn, comic.isbn_source, comic.isbn_checked) == (PRINT, "comicinfo", True)
        side = sidecar.read(path)
        assert side["isbn"] == {"value": PRINT, "source": "comicinfo", "alternates": []}


def test_indicia_text_of_the_collected_pass(libs, monkeypatch):  # noqa: F811
    """The indicia page text the collected-issues detection reads anyway gives the ISBN (no second OCR); an ISBN
    from ComicInfo.xml stays the primary one."""
    from app.services import collected

    def fake_find(path, names, count, langs, use_ocr, seen=None, **_names):
        seen.append(f"Collects SAGA #1-6. First printing 2012. ISBN {TEN}")
        return [collected.IssueRange("Saga", "1", "6")], "Collects SAGA #1-6", "ocr"

    monkeypatch.setattr(collected, "find_in_file", fake_find)
    with session_scope() as db:
        lib = _comics_lib(db)
        bare = import_file(db, _cbz(Path(lib.path) / "Indicia Saga" / "Indicia Saga v02 (2013) (TPB).cbz"))
        with_ci = import_file(db, _cbz(Path(lib.path) / "Indicia Saga" / "Indicia Saga v01 (2012) (TPB).cbz",
                                       f"<ComicInfo><Format>TPB</Format><GTIN>{PRINT}</GTIN></ComicInfo>"))
        bare.collected_status = with_ci.collected_status = "pending"
        ids = [bare.id, with_ci.id]
    jobs.HANDLERS["collected"](Ctx(), {"comic_ids": ids})
    with session_scope() as db:
        bare, with_ci = db.get(Comic, ids[0]), db.get(Comic, ids[1])
        assert (bare.isbn, bare.isbn_source) == (EBOOK, "indicia")
        assert (with_ci.isbn, with_ci.isbn_source) == (PRINT, "comicinfo")
        assert isbn.alternates(with_ci) == [EBOOK]


# --- backfill, sidecar, editor, search, OPDS ----------------------------------------------------------------------

def test_backfill_reads_books_and_is_idempotent(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        path = _epub(Path(books.path) / "Ann Writer" / "Backfilled.epub",
                     [f'<dc:identifier opf:scheme="ISBN">{PRINT}</dc:identifier>'])
        comic = import_file(db, path)
        comic.isbn = comic.isbn_source = comic.isbn_alternates = None  # as 0.30 left it
        comic.isbn_checked = False
        db.flush()
        Path(str(path) + ".comicvine.json").unlink(missing_ok=True)
        from app.services import upgrades

        assert comic.id in upgrades.isbn_unread(db)
        cid = comic.id
    jobs.HANDLERS["isbn_read"](Ctx(), {})
    side = Path(str(path) + ".comicvine.json")
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert (comic.isbn, comic.isbn_source, comic.isbn_checked) == (PRINT, "epub", True)
        from app.services import upgrades

        assert cid not in upgrades.isbn_unread(db)
        comic.isbn_checked = False  # asked again (a second press): the same file gives the same result
    first = side.stat().st_mtime_ns
    jobs.HANDLERS["isbn_read"](Ctx(), {"comic_ids": [cid]})
    with session_scope() as db:
        assert db.get(Comic, cid).isbn == PRINT
    assert side.stat().st_mtime_ns == first  # nothing changed: the sidecar is not rewritten


def test_sidecar_round_trip_after_a_database_loss(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        path = _epub(Path(books.path) / "Ann Writer" / "Kept.epub", [f"<dc:identifier>urn:isbn:{PRINT}</dc:identifier>"])
        comic = import_file(db, path)
        isbn.set_by_owner(comic, EBOOK)  # the user typed another one: locked, kept in the sidecar
        from app.services.library import lock, save_sidecar

        lock(comic, "isbn")
        save_sidecar(db, comic)
        db.delete(comic)
    with session_scope() as db:
        again = import_file(db, path)
        assert (again.isbn, again.isbn_source) == (EBOOK, "manual")
        assert isbn.alternates(again) == [PRINT] and "isbn" in json.loads(again.locked_fields_json)


def test_editor_validates_and_locks_and_search_and_opds(libs):  # noqa: F811
    with session_scope() as db:
        lib = _comics_lib(db)
        path = _cbz(Path(lib.path) / "Saga" / "Saga v03 (2014) (TPB).cbz",
                    f"<ComicInfo><Series>Saga</Series><Format>TPB</Format><GTIN>{PRINT}</GTIN></ComicInfo>")
        cid = import_file(db, path).id
    client = _client(app, "isbn-admin", True)
    try:
        bad = client.patch(f"/api/comics/{cid}", json={"isbn": "978-0-0000-0011-0"}, headers=H)
        assert bad.status_code == 400 and "check digit" in bad.json()["detail"]
        ok = client.patch(f"/api/comics/{cid}", json={"isbn": TEN}, headers=H)
        assert ok.status_code == 200
        body = ok.json()
        assert (body["isbn"], body["isbn_source"]) == (EBOOK, "manual") and "isbn" in body["locked_fields"]
        assert PRINT in body["isbn_alternates"]
        # a rescan and the backfill never change what the user typed
        with session_scope() as db:
            comic = scanner.process_file(db, _comics_lib(db), path, path.stat(), force=True)
            assert comic.isbn == EBOOK
        jobs.HANDLERS["isbn_read"](Ctx(), {"comic_ids": [cid]})
        with session_scope() as db:
            assert db.get(Comic, cid).isbn == EBOOK
        for q in (EBOOK, "978-0-306-40615-7", TEN, "0306406152", "ISBN 978-0-306-40615-7", PRINT):
            items = client.get(f"/api/comics?q={q}", headers=H).json()["items"]
            assert cid in [c["id"] for c in items], q
        key = client.post("/api/keys", json={"name": "isbn reader"}, headers=H).json()["key"]
        feed = client.get(f"/opds/key/{key}/search?q=978-0-306-40615-7")
        assert feed.status_code == 200
        root = ET.fromstring(feed.text)
        ids = [e.text for e in root.iter("{http://purl.org/dc/elements/1.1/}identifier")]
        assert f"urn:isbn:{EBOOK}" in ids
    finally:
        client.__exit__(None, None, None)


# --- the AI ----------------------------------------------------------------------------------------------------

def test_ai_isbn_only_with_file_evidence(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        path = _epub(Path(books.path) / "Ann Writer" / "AI Pick.epub",
                     [f'<dc:identifier opf:scheme="ISBN">{PRINT}</dc:identifier>',
                      f'<dc:identifier opf:scheme="ISBN">{EBOOK}</dc:identifier>'])
        comic = import_file(db, path)
        assert (comic.isbn, isbn.alternates(comic)) == (PRINT, [EBOOK])
        made_up = "9780000000125"  # a valid ISBN that is nowhere in the file
        assert normalize_isbn(made_up) == made_up
        assert isbn.accept_ai(comic, made_up) is None
        assert isbn.accept_ai(comic, "978-0-0000-0011-0") is None  # bad check digit
        ai_fill.apply_book(comic, {"isbn": made_up, "confidence": 0.95}, "fake")
        assert (comic.isbn, comic.isbn_source) == (PRINT, "epub")  # never stored
        ai_fill.apply_book(comic, {"isbn": "0-306-40615-2", "confidence": 0.95}, "fake")
        assert (comic.isbn, comic.isbn_source) == (EBOOK, "ai")  # one of the file's own: the AI's pick
        assert isbn.alternates(comic) == [PRINT]


def test_ai_prompt_gets_the_candidates_and_the_suggestion_is_filtered(libs, monkeypatch):  # noqa: F811
    from app.services import ai

    seen = {}

    def fake_ask(settings, prompt, cover, *a, **kw):
        seen["prompt"] = prompt
        return {"title": "AI Pick", "isbn": "9780000000125", "confidence": 0.9}

    monkeypatch.setattr(ai, "_ask", fake_ask)
    with session_scope() as db:
        comic = db.scalar(select(Comic).where(Comic.file_name == "AI Pick.epub"))
        data = ai.suggest({"ai_send_cover": False}, comic)
        assert PRINT in seen["prompt"] and "isbn_candidates" in seen["prompt"]
        assert data["isbn"] == "9780000000125"  # what the model said ...
        assert isbn.accept_ai(comic, data["isbn"]) is None  # ... is dropped before anyone sees or stores it
