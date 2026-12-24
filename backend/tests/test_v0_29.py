"""Specials and variant covers dropped onto a series page, other formats and attachments
dropped onto a book, and every file in Books settled as "skipped" for ComicVine."""

import io
import json
import logging
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import event, select

from app.db import session_scope
from app.models import Comic, Library, Series, TrashItem, VariantCover
from app.services import duplicates, reorganize, trash, variants
from app.services.library import settle_books_meta
from tests.test_duplicates_bulk import _client
from tests.test_file_safety_0_26 import H, _books_lib, _pdf
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)


def _admin():
    from app.main import app

    return _client(app, "extras-admin", admin=True)


def _reader():
    from app.main import app

    return _client(app, "extras-reader", admin=False)


def _cbz_bytes(tag: str) -> bytes:
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(3):
            img = io.BytesIO()
            Image.new("RGB", (60, 90), (i * 60, 30, 90)).save(img, "JPEG", comment=f"{tag}-{i}".encode())
            zf.writestr(f"{i:03d}.jpg", img.getvalue())
    return buf.getvalue()


def _jpeg(color=(200, 10, 10)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 180), color).save(buf, "JPEG")
    return buf.getvalue()


def _series_with(libs, name: str, numbers=(1, 2, 4)) -> tuple[int, list[int], Path]:  # noqa: F811
    folder = libs / "Comics" / "Ztest Pub" / name
    ids = []
    with session_scope() as db:
        for n in numbers:
            ids.append(import_file(db, make_cbz(folder / f"{name} {n:03d} (2020).cbz")).id)
        db.commit()
        series_id = db.get(Comic, ids[0]).series_id
        assert series_id and all(db.get(Comic, i).series_id == series_id for i in ids)
    return series_id, ids, folder


# --- specials ----------------------------------------------------------------------------------------------------

def test_special_upload_lands_in_the_series_its_own_section_and_out_of_the_gaps(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Frogs")
    admin = _admin()
    res = admin.put(f"/api/series/{series_id}/upload", params={"name": "Ztest Frogs Annual 001 (2021).cbz",
                                                                "kind": "special"},
                    content=_cbz_bytes("annual"), headers=H)
    assert res.status_code == 200, res.text
    special_id = res.json()["comic_id"]
    with session_scope() as db:
        special = db.get(Comic, special_id)
        assert special.special and special.series_id == series_id  # this series, not "Ztest Frogs Annual"
        assert Path(special.path).parent == folder  # next to the issues: the folder template's place
        assert json.loads(Path(special.path + ".comicvine.json").read_text())["special"] is True
    detail = admin.get(f"/api/series/{series_id}").json()
    assert [c["id"] for c in detail["specials"]] == [special_id]
    assert special_id not in [c["id"] for c in detail["comics"]]
    assert [m["number"] for m in detail["missing"]] == ["3"]  # Annual #1 neither fills nor makes a gap
    assert detail["extras"] is True
    # a rescan of the folder keeps it where it is
    with session_scope() as db:
        comic = db.get(Comic, special_id)
        import os

        os.utime(comic.path, (1, 1))
        again = import_file(db, Path(comic.path))
        assert again.series_id == series_id and again.special
        db.commit()


def test_a_special_is_no_duplicate_of_the_issue_with_its_number(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Dupe", numbers=(1, 2))
    with session_scope() as db:
        sp = import_file(db, make_cbz(folder / "Ztest Dupe 001 (2020) Holiday.cbz"))
        sp.special = True
        sp.series_id = series_id
        db.commit()
        duplicates.detect(db)
        from app.models import DuplicateMember

        groups = {m.group_id for m in db.scalars(select(DuplicateMember).where(DuplicateMember.comic_id == sp.id))}
        assert not groups


def test_special_name_clash_gets_a_suffix_and_never_overwrites(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Clash", numbers=(1,))
    taken = folder / "Ztest Clash Special.cbz"
    taken.write_bytes(b"not mine to overwrite")
    admin = _admin()
    res = admin.put(f"/api/series/{series_id}/upload", params={"name": "Ztest Clash Special.cbz", "kind": "special"},
                    content=_cbz_bytes("clash"), headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["file_name"] == "Ztest Clash Special (2).cbz"
    assert taken.read_bytes() == b"not mine to overwrite"
    assert not list(folder.glob(".rc-upload-*"))


def test_mark_and_unmark_a_special(libs):  # noqa: F811
    series_id, ids, _ = _series_with(libs, "Ztest Mark", numbers=(1, 2))
    admin = _admin()
    assert admin.post(f"/api/comics/{ids[1]}/special", json={"special": True}, headers=H).json()["special"] is True
    assert [c["id"] for c in admin.get(f"/api/series/{series_id}").json()["specials"]] == [ids[1]]
    assert admin.post(f"/api/comics/{ids[1]}/special", json={"special": False}, headers=H).status_code == 200
    assert admin.get(f"/api/series/{series_id}").json()["specials"] == []


def test_a_trashed_special_comes_back_into_its_series(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Back", numbers=(1,))
    admin = _admin()
    res = admin.put(f"/api/series/{series_id}/upload", params={"name": "Other Name Annual.cbz", "kind": "special"},
                    content=_cbz_bytes("back"), headers=H)
    special_id = res.json()["comic_id"]
    with session_scope() as db:
        item = trash.move_to_trash(db, db.get(Comic, special_id), commit=True)
        item_id = item.id
    with session_scope() as db:
        trash.restore_item(db, db.get(TrashItem, item_id), commit=True)
    with session_scope() as db:
        c = db.get(Comic, special_id)
        assert c.series_id == series_id and c.special and not c.trashed


# --- variant covers ------------------------------------------------------------------------------------------------

def _variant(admin, series_id, name="Ztest #5 variant.jpg", comic_id=None, color=(200, 10, 10)):
    params = {"name": name, "kind": "variant"}
    if comic_id:
        params["comic_id"] = comic_id
    res = admin.put(f"/api/series/{series_id}/upload", params=params, content=_jpeg(color), headers=H)
    assert res.status_code == 200, res.text
    return res.json()["variant"]


def test_variant_upload_is_stored_listed_and_linked_to_an_issue(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Covers")
    admin = _admin()
    v = _variant(admin, series_id, comic_id=ids[1])
    with session_scope() as db:
        row = db.get(VariantCover, v["id"])
        assert Path(row.path) == folder / "Variant covers" / "Ztest #5 variant.jpg"
        assert row.comic_id == ids[1] and row.width == 120 and row.file_size > 0
    detail = admin.get(f"/api/series/{series_id}").json()
    assert [x["id"] for x in detail["variants"]] == [v["id"]]
    assert detail["variants"][0]["comic_label"] == "#2"
    assert [x["id"] for x in admin.get(f"/api/comics/{ids[1]}").json()["variants"]] == [v["id"]]
    assert admin.get(v["thumb_url"]).headers["content-type"] == "image/webp"
    assert admin.get(v["image_url"]).content == _jpeg()
    # relink to the series, name it
    res = admin.patch(f"/api/variants/{v['id']}", json={"comic_id": None, "label": "Ztest virgin"}, headers=H)
    assert res.json()["comic_id"] is None and res.json()["label"] == "Ztest virgin"
    # a comic of another series is refused
    other, other_ids, _ = _series_with(libs, "Ztest Elsewhere", numbers=(1,))
    assert admin.patch(f"/api/variants/{v['id']}", json={"comic_id": other_ids[0]}, headers=H).status_code == 400


def test_the_scanner_never_reads_the_variant_folder(libs):  # noqa: F811
    from app.services.scanner import library_files

    series_id, ids, folder = _series_with(libs, "Ztest Skip", numbers=(1,))
    _variant(_admin(), series_id, name="cover.jpg")
    make_cbz(folder / "Variant covers" / "single image.cbz", pages=1)  # even a comic archive put there by hand
    with session_scope() as db:
        lib = db.scalar(select(Library).where(Library.name == "Comics"))
        found = [p for p, _ in library_files(lib, Path(lib.path))]
    assert not [p for p in found if "Variant covers" in p.parts]


def test_variant_name_clash_and_wrong_types(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Vclash", numbers=(1,))
    admin = _admin()
    first = _variant(admin, series_id, name="v.jpg")
    second = _variant(admin, series_id, name="v.jpg", color=(1, 200, 1))
    assert first["file_name"] == "v.jpg" and second["file_name"] == "v (2).jpg"
    assert (folder / "Variant covers" / "v.jpg").read_bytes() == _jpeg()
    bad = admin.put(f"/api/series/{series_id}/upload", params={"name": "x.cbz", "kind": "variant"},
                    content=b"PK", headers=H)
    assert bad.status_code == 400
    bad = admin.put(f"/api/series/{series_id}/upload", params={"name": "x.jpg", "kind": "special"},
                    content=_jpeg(), headers=H)
    assert bad.status_code == 400
    not_image = admin.put(f"/api/series/{series_id}/upload", params={"name": "y.png", "kind": "variant"},
                          content=b"no image here", headers=H)
    assert not_image.status_code == 400
    assert not (folder / "Variant covers" / "y.png").exists()
    assert not list((folder / "Variant covers").glob(".rc-upload-*"))


def test_non_admins_cannot_drop_files(libs):  # noqa: F811
    series_id, ids, _ = _series_with(libs, "Ztest Reader", numbers=(1,))
    reader = _reader()
    res = reader.put(f"/api/series/{series_id}/upload", params={"name": "a.jpg", "kind": "variant"},
                     content=_jpeg(), headers=H)
    assert res.status_code == 403
    res = reader.put(f"/api/comics/{ids[0]}/book/upload", params={"name": "a.zip", "role": "attachment"},
                     content=b"PK", headers=H)
    assert res.status_code == 403
    assert reader.post(f"/api/comics/{ids[0]}/special", json={"special": True}, headers=H).status_code == 403


def test_variant_trash_and_restore(libs, caplog):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Vtrash", numbers=(1,))
    admin = _admin()
    v = _variant(admin, series_id, name="gone.jpg")
    with caplog.at_level(logging.INFO, logger="app.audit"):
        res = admin.post(f"/api/variants/{v['id']}/trash", headers=H)
    assert res.status_code == 200
    assert any("FILE trash variant cover" in r.getMessage() for r in caplog.records)
    assert not (folder / "Variant covers" / "gone.jpg").exists()
    assert admin.get(f"/api/series/{series_id}").json()["variants"] == []
    trash_id = res.json()["trash_id"]
    listed = [i for i in admin.get("/api/trash").json()["items"] if i["id"] == trash_id]
    assert listed and listed[0]["reason"] == "variant"
    assert admin.post(f"/api/trash/{trash_id}/restore", headers=H).status_code == 200
    assert (folder / "Variant covers" / "gone.jpg").read_bytes() == _jpeg()
    assert [x["id"] for x in admin.get(f"/api/series/{series_id}").json()["variants"]] == [v["id"]]
    # deleted for good: file and row
    res = admin.post(f"/api/variants/{v['id']}/trash", headers=H)
    assert admin.delete(f"/api/trash/{res.json()['trash_id']}", headers=H).status_code == 200
    with session_scope() as db:
        assert db.get(VariantCover, v["id"]) is None


def test_variants_move_with_the_series_on_tidy_up(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Mover", numbers=(1, 2))
    v = _variant(_admin(), series_id, name="m.jpg")
    with session_scope() as db:
        s = db.get(Series, series_id)
        s.publisher_id = None
        for cid in ids:  # the comics now name another publisher: tidy-up moves them
            db.get(Comic, cid).publisher_name = "Ztest Newpub"
        db.commit()
        out = reorganize.apply(db)
        assert out["moved"] >= 2 and out["variants_moved"] >= 1
        new_folder = Path(db.get(Comic, ids[0]).path).parent
        assert new_folder != folder
        row = db.get(VariantCover, v["id"])
        assert Path(row.path) == new_folder / "Variant covers" / "m.jpg" and Path(row.path).is_file()
    assert not folder.exists()  # the old series folder went once empty


def test_variants_follow_their_comics_to_another_library(libs):  # noqa: F811
    series_id, ids, folder = _series_with(libs, "Ztest Lib", numbers=(1,))
    admin = _admin()
    v = _variant(admin, series_id, name="l.jpg", comic_id=ids[0])
    with session_scope() as db:
        manga = db.scalar(select(Library).where(Library.kind == "manga", Library.is_dump.is_(False)))
        if manga is None:
            manga = Library(name="Manga", path=str(libs / "Manga"), kind="manga", sort_order=1)
            db.add(manga)
            db.commit()
        manga_id = manga.id
    assert admin.patch(f"/api/comics/{ids[0]}", json={"library_id": manga_id}, headers=H).status_code == 200
    with session_scope() as db:
        comic = db.get(Comic, ids[0])
        row = db.get(VariantCover, v["id"])
        assert row.series_id == comic.series_id != series_id
        assert Path(row.path).parent == Path(comic.path).parent / "Variant covers" and Path(row.path).is_file()


def test_books_and_artbooks_get_no_extras(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        from tests.test_v0_28 import _epub

        book = import_file(db, _epub(libs / "Books" / "Ztest Author" / "Ztest Nobook.epub", "Ztest Nobook"))
        db.commit()
        sid = book.series_id
    res = _admin().put(f"/api/series/{sid}/upload", params={"name": "a.jpg", "kind": "variant"}, content=_jpeg(),
                       headers=H)
    assert res.status_code == 400


# --- a book: another format, an attachment -------------------------------------------------------------------------

def _book(libs, name: str):  # noqa: F811
    from tests.test_v0_28 import _epub

    with session_scope() as db:
        _books_lib(db, libs)
        book = import_file(db, _epub(libs / "Books" / "Ztest Author" / f"{name}.epub", name))
        db.commit()
        return book.id, Path(book.path).parent


def test_dropped_attachment_and_format_are_grouped_with_the_book(libs, tmp_path):  # noqa: F811
    book_id, folder = _book(libs, "Ztest Dropbook")
    admin = _admin()
    res = admin.put(f"/api/comics/{book_id}/book/upload", params={"name": "maps and extras.zip",
                                                                   "role": "attachment", "label": "Maps"},
                    content=b"PK\x05\x06" + b"\0" * 18, headers=H)
    assert res.status_code == 200, res.text
    att = res.json()["comic_id"]
    pdf = _pdf(tmp_path / "ztest-format-src.pdf").read_bytes()
    res = admin.put(f"/api/comics/{book_id}/book/upload", params={"name": "whatever.pdf", "role": "format"},
                    content=pdf, headers=H)
    assert res.status_code == 200, res.text
    fmt = res.json()["comic_id"]
    assert res.json()["file_name"] == "Ztest Dropbook.pdf"  # named like the book
    with session_scope() as db:
        a, f = db.get(Comic, att), db.get(Comic, fmt)
        assert (a.book_id, a.file_role, a.attachment_label, a.format) == (book_id, "attachment", "Maps", "attachment")
        assert (f.book_id, f.file_role) == (book_id, "format")
        assert a.series_id is None and f.series_id is None
        assert f.meta_status == "skipped" and a.meta_status == "skipped"
        assert Path(a.path).parent == folder
    info = admin.get(f"/api/comics/{book_id}").json()["book_files"]
    assert {x["id"] for x in info["files"]} == {book_id, att, fmt}


def test_a_fifth_format_or_a_wrong_type_is_refused(libs, tmp_path):  # noqa: F811  (0.74: 4 formats, AZW3 its own)
    book_id, folder = _book(libs, "Ztest Fullbook")
    admin = _admin()
    pdf = _pdf(tmp_path / "ztest-format-src2.pdf").read_bytes()
    assert admin.put(f"/api/comics/{book_id}/book/upload", params={"name": "a.pdf", "role": "format"},
                     content=pdf, headers=H).status_code == 200
    import bookfiles

    mobi = bookfiles.make_mobi(tmp_path / "ztest-src.mobi", "Ztest Fullbook", "A. Ztest").read_bytes()
    assert admin.put(f"/api/comics/{book_id}/book/upload", params={"name": "a.mobi", "role": "format"},
                     content=mobi, headers=H).status_code == 200
    azw3 = bookfiles.make_mobi(tmp_path / "ztest-src.azw3", "Ztest Fullbook", "A. Ztest").read_bytes()
    assert admin.put(f"/api/comics/{book_id}/book/upload", params={"name": "a.azw3", "role": "format"},
                     content=azw3, headers=H).status_code == 200  # 0.74: AZW3 is a 4th format, not a MOBI version
    res = admin.put(f"/api/comics/{book_id}/book/upload", params={"name": "a.fb2", "role": "format"},
                    content=b"<FictionBook/>", headers=H)
    assert res.status_code == 409 and "4 formats" in res.json()["detail"]
    res = admin.put(f"/api/comics/{book_id}/book/upload", params={"name": "b.epub", "role": "format"},
                    content=b"PK", headers=H)
    assert res.status_code == 409  # an EPUB is already there
    res = admin.put(f"/api/comics/{book_id}/book/upload", params={"name": "notes.docx", "role": "attachment"},
                    content=b"PK", headers=H)
    assert res.status_code == 400
    assert not list(folder.glob(".rc-upload-*")) and not (folder / "Ztest Fullbook.fb2").exists()


def test_book_attachment_name_clash_gets_a_suffix(libs):  # noqa: F811
    book_id, folder = _book(libs, "Ztest Clashbook")
    (folder / "extras.zip").write_bytes(b"someone else's")
    res = _admin().put(f"/api/comics/{book_id}/book/upload", params={"name": "extras.zip", "role": "attachment"},
                       content=b"PK\x05\x06" + b"\0" * 18, headers=H)
    assert res.status_code == 200 and res.json()["file_name"] == "extras (2).zip"
    assert (folder / "extras.zip").read_bytes() == b"someone else's"


# --- Books: nothing waits for ComicVine ------------------------------------------------------------------------------

def test_no_book_file_waits_for_comicvine(libs):  # noqa: F811
    """The PDF of an EPUB+PDF book used to stay "pending" for ever (the metadata job never takes the
    format "book"). Every file of Books gets its Books status: the book waits for the AI, its other format shares
    the result ("skipped" on its own), never "pending"."""
    from tests.test_v0_28 import _epub

    with session_scope() as db:
        _books_lib(db, libs)
        folder = libs / "Books" / "Ztest Lampa"
        epub = import_file(db, _epub(folder / "Ztest Lampa.epub", "Ztest Lampa"))
        pdf = import_file(db, _pdf(folder / "Ztest Lampa.pdf"))
        db.commit()
        assert pdf.book_id == epub.id
        assert epub.meta_status == "ai_wait" and pdf.meta_status == "skipped"
        # rows an older build left pending are settled at startup, every time, idempotently
        epub.meta_status, pdf.meta_status = "pending", "error"
        db.commit()
        assert settle_books_meta(db) >= 2
        assert settle_books_meta(db) == 0
        assert db.get(Comic, epub.id).meta_status == "ai_wait" and db.get(Comic, pdf.id).meta_status == "skipped"
        db.commit()


# --- books: file name, then the AI -----------------------------------------------------------------------------

@pytest.mark.parametrize("stem,author,title", [
    ("Bernacki Andrzej - Drewniany most", "Andrzej Bernacki", "Drewniany most"),  # surname first: given name first
    ("Andrzej Bernacki - Drewniany most", "Andrzej Bernacki", "Drewniany most"),
    ("Thomas James - Some Title", "Thomas James", "Some Title"),  # both could be given names: as written
    ("Kowalczyk Zqbor - Some Title", "Kowalczyk Zqbor", "Some Title"),  # unknown: as written
    ("Ogrodnik 3.0, czyli sieć n - Andrzej Bernacki", "Andrzej Bernacki", "Ogrodnik 3.0, czyli sieć n"),
    ("Ćwiklewski Adam - Mglista przystań 02 - Taki chłód cichy", "Adam Ćwiklewski", "Taki chłód cichy"),
    ("Terry Pratchett - Mort (1987)", "Terry Pratchett", "Mort"),
    ("Vol 3 - Something", None, "Vol 3 - Something"),
])
def test_book_file_names(stem, author, title):
    from app.services.books import parse_book_filename

    got = parse_book_filename(stem)
    assert (got["author"], got["title"]) == (author, title)
    if "przystań" in stem:
        assert (got["series"], got["number"]) == ("Mglista przystań", "2")
    if "Mort" in stem:
        assert got["year"] == 1987


def _plain_epub(path: Path) -> Path:
    """An EPUB without title or author of its own: the file name is all the scan has."""
    import zipfile

    path.parent.mkdir(parents=True, exist_ok=True)
    opf = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
           '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"></metadata>'
           '<manifest><item id="c" href="c.xhtml" media-type="application/xhtml+xml"/></manifest>'
           '<spine><itemref idref="c"/></spine></package>')
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" '
                    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile '
                    'full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        zf.writestr("content.opf", opf)
        zf.writestr("c.xhtml", "<html><body><p>Ztest</p></body></html>")
    return path


def _ai(monkeypatch, answer=None, error=None):
    from app.services import ai_fill

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    asked = []

    def fake(settings, comic):
        asked.append(comic.id)
        if error:
            from app.services.ai import ProviderUnavailable

            raise ProviderUnavailable(error)
        return answer

    monkeypatch.setattr("app.services.ai.suggest", fake)
    return asked


def test_books_get_the_name_then_the_ai_shared_by_their_formats(libs, monkeypatch):  # noqa: F811
    from app import jobs

    folder = libs / "Books" / "Ztest Bernacki"
    with session_scope() as db:
        _books_lib(db, libs)
        book = import_file(db, _plain_epub(folder / "Ogrodnik 3.0, czyli sieć n - Andrzej Bernacki.epub"))
        pdf = import_file(db, _pdf(folder / "Ogrodnik 3.0, czyli sieć n - Andrzej Bernacki.pdf"))
        db.commit()
        assert book.title == "Ogrodnik 3.0, czyli sieć n"
        assert json.loads(book.creators_json) == {"author": ["Andrzej Bernacki"]}
        assert book.meta_status == "ai_wait" and pdf.book_id == book.id
        book_id, pdf_id = book.id, pdf.id
    asked = _ai(monkeypatch, {"title": "Ogrodnik 3.0, czyli sieć nad doliną", "writer": ["Someone Else"],
                              "year": 2019, "publisher": "Ztest Wydawnictwo", "language": "pl",
                              "summary": "Ztest about garden botany. " * 3, "tags": ["botany"],
                              "series": None, "number": None, "confidence": 0.9})
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert book_id in asked and pdf_id not in asked  # one question per book
    with session_scope() as db:
        b, p = db.get(Comic, book_id), db.get(Comic, pdf_id)
        assert b.title == "Ogrodnik 3.0, czyli sieć nad doliną"  # the cut title completed
        assert json.loads(b.creators_json) == {"author": ["Andrzej Bernacki"]}  # the name's author is kept
        assert (b.year, b.publisher_name, b.language, b.meta_status) == (2019, "Ztest Wydawnictwo", "pl", "ai")
        assert "Botany" in [t.name for t in b.tags]  # 0.53: an AI tag starts with a capital letter
        # the PDF shares the result where it had nothing; its title, cut by the same file name, is completed too
        assert (p.year, p.publisher_name, p.meta_status) == (2019, "Ztest Wydawnictwo", "ai")
        assert p.title == "Ogrodnik 3.0, czyli sieć nad doliną"


def test_book_without_an_ai_keeps_the_name_and_is_asked_again(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services.library import lock

    folder = libs / "Books" / "Ztest Most"
    with session_scope() as db:
        _books_lib(db, libs)
        book = import_file(db, _plain_epub(folder / "Bernacki Andrzej - Drewniany most.epub"))
        db.commit()
        assert (book.title, json.loads(book.creators_json)) == ("Drewniany most", {"author": ["Andrzej Bernacki"]})
        book_id = book.id
    asked = _ai(monkeypatch, error="connection refused")
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert book_id in asked
    with session_scope() as db:
        b = db.get(Comic, book_id)
        assert b.meta_status == "ai_wait" and b.title == "Drewniany most"  # kept, and asked again next time
        b.title = "Drewniany most (my edit)"
        lock(b, "title")  # the user's edit
        db.commit()
    asked = _ai(monkeypatch, {"title": "Drewniany most. Opowieść o rzece", "year": 2019, "confidence": 0.9,
                              "writer": ["Andrzej Bernacki"]})
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    assert book_id in asked
    with session_scope() as db:
        b = db.get(Comic, book_id)
        assert b.title == "Drewniany most (my edit)" and b.year == 2019 and b.meta_status == "ai"


def test_books_by_file_name_only_never_wait_for_the_ai(libs):  # noqa: F811
    from app import settings_store

    with session_scope() as db:
        _books_lib(db, libs)
        settings_store.set_setting(db, "book_source", "filename")
        db.commit()
        try:
            book = import_file(db, _plain_epub(libs / "Books" / "Ztest Only" / "Ztest Author - Ztest Only.epub"))
            assert book.meta_status == "skipped"
        finally:
            settings_store.set_setting(db, "book_source", "filename_ai")
            db.commit()


def test_books_filed_earlier_are_an_update_task(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services import upgrades

    with session_scope() as db:
        _books_lib(db, libs)
        old = import_file(db, _plain_epub(libs / "Books" / "Ztest Old" / "Ztest Writer - Ztest Old.epub"))
        old.meta_status = "skipped"  # as 0.28 left it
        db.commit()
        old_id = old.id
        assert old_id in upgrades.books_without_ai(db)
    monkeypatch.setattr(jobs, "enqueue", lambda *a, **kw: 1)  # the follow-up only queues (not for later tests)
    monkeypatch.setattr(jobs, "_follow_up", lambda *a, **kw: None)
    loaded: list[int] = []
    note = lambda comic, _context: loaded.append(comic.id)  # noqa: E731
    event.listen(Comic, "load", note)
    try:
        jobs.HANDLERS["books_ai"](Ctx(), {})
    finally:
        event.remove(Comic, "load", note)
    assert loaded == []  # one mark for every book: no row is read whole, a large library has thousands
    with session_scope() as db:
        assert db.get(Comic, old_id).meta_status == "ai_wait"
        assert old_id not in upgrades.books_without_ai(db)


# --- 0.46: one order for every format (metadata_order), was a source per format (0.29) ----------------------------

def _two_pending(libs, tag: str) -> tuple[int, int]:  # noqa: F811
    with session_scope() as db:
        issue = import_file(db, make_cbz(libs / "Comics" / "Ztest Src" / f"Ztest {tag} 001 (2020).cbz"))
        tpb = import_file(db, make_cbz(libs / "Comics" / "Ztest Src" / f"Ztest {tag} TPB Vol. 01 (2020).cbz"))
        issue.meta_status, tpb.meta_status = "pending", "pending"
        issue.format, tpb.format = "issue", "tpb"
        db.commit()
        return issue.id, tpb.id


def _run_metadata_job(monkeypatch) -> list:
    from app import jobs, settings_store

    seen = []
    monkeypatch.setattr("app.services.comicvine.auto_match", lambda cv, **kw: seen.append(kw.get("series")))
    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "ztest-key")
        db.commit()
    try:
        jobs.HANDLERS["metadata"](Ctx(), {})
    except Exception:  # noqa: BLE001 - the fake ComicVine is not a real one; only who was asked counts
        pass
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
            db.commit()
    return seen


def test_ai_first_takes_every_format_and_comicvine_first_none(libs, monkeypatch):  # noqa: F811
    from app import settings_store
    from app.services import ai_fill

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local", "_language": "English"}])
    issue_id, tpb_id = _two_pending(libs, "Srcone")
    with session_scope() as db:
        assert settings_store.get_setting(db, "metadata_order") == "ai_first"  # the default
        first = ai_fill.ai_first_formats(db)
        assert {"issue", "tpb", "unknown", "manga"} <= set(first)
        # ComicVine running on its own: the AI still takes the pending issue and TPB at once
        ids = set(db.scalars(ai_fill.candidates_query(True, first).with_only_columns(Comic.id)))
        assert {issue_id, tpb_id} <= ids
    seen = _run_metadata_job(monkeypatch)  # the automatic ComicVine job leaves both to the AI
    assert not [x for x in seen if x and x.startswith("Ztest Srcone")]
    with session_scope() as db:
        assert db.get(Comic, tpb_id).meta_status == "pending" and db.get(Comic, issue_id).meta_status == "pending"
        settings_store.set_setting(db, "metadata_order", "comicvine_first")
        db.commit()
    try:
        with session_scope() as db:
            assert ai_fill.ai_first_formats(db) == []
            # ComicVine running on its own takes every pending comic first; the AI only what it cannot find
            ids = set(db.scalars(ai_fill.candidates_query(True, []).with_only_columns(Comic.id)))
            assert issue_id not in ids and tpb_id not in ids
        # 0.46: with an AI on, the AI fill asks ComicVine first itself (tests/test_ai_comicvine.py): the
        # metadata job matches nothing
        seen = _run_metadata_job(monkeypatch)
        assert not [x for x in seen if x and x.startswith("Ztest Srcone")]
        monkeypatch.setattr(ai_fill, "providers_for", lambda db: [])  # no AI: the metadata job matches them
        seen = _run_metadata_job(monkeypatch)
        assert len([x for x in seen if x and x.startswith("Ztest Srcone")]) == 2  # the issue and the TPB
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "metadata_order", "ai_first")
            for cid in (issue_id, tpb_id):
                db.get(Comic, cid).meta_status = "skipped"  # out of the other tests' way
            db.commit()


def test_without_an_ai_every_format_goes_to_comicvine(libs, monkeypatch):  # noqa: F811
    from app.services import ai_fill

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [])
    with session_scope() as db:
        assert ai_fill.ai_first_formats(db) == []


def test_the_setting_is_validated_and_applies(libs, monkeypatch):  # noqa: F811
    from app import settings_store
    from app.services import ai_fill

    monkeypatch.setattr(ai_fill, "providers_for", lambda db: [{"_provider_id": "local"}])
    admin = _admin()
    # 0.46: book_source (was metadata_source "book") holds the books' choice; the comics' order is
    # metadata_order
    assert admin.put("/api/admin/settings", json={"book_source": "magic"}, headers=H).status_code == 400
    assert admin.put("/api/admin/settings", json={"book_source": {"book": "filename"}}, headers=H).status_code == 400
    assert admin.put("/api/admin/settings", json={"metadata_order": "comicvine"}, headers=H).status_code == 400
    assert admin.put("/api/admin/settings", json={"metadata_order": "comicvine_first",
                                                  "book_source": "filename"}, headers=H).status_code == 200
    with session_scope() as db:
        assert settings_store.get_setting(db, "book_source") == "filename"
        assert ai_fill.ai_first_formats(db) == []
        settings_store.set_setting(db, "metadata_order", "ai_first")
        assert "issue" in ai_fill.ai_first_formats(db)
        settings_store.set_setting(db, "auto_ai_fill", False)  # the automatic AI is off: ComicVine for everything
        assert ai_fill.ai_first_formats(db) == []
        settings_store.set_setting(db, "auto_ai_fill", True)
        settings_store.set_setting(db, "book_source", "filename_ai")
        db.commit()


class Ctx:
    job_id = 0

    def update(self, **kw):
        pass

    def fail_item(self, item_id, error):
        pass


# --- book formats on cards; e-readers get EPUB only ----------------------------------------------------------------

def _epub_pdf_book(libs, name: str):  # noqa: F811
    from tests.test_v0_28 import _epub

    with session_scope() as db:
        _books_lib(db, libs)
        folder = libs / "Books" / name
        epub = import_file(db, _epub(folder / f"{name}.epub", name))
        pdf = import_file(db, _pdf(folder / f"{name}.pdf"))
        db.commit()
        assert pdf.book_id == epub.id
        return epub.id, pdf.id, epub.series_id


def _opds(admin, path):
    import re

    res = admin.get(path)
    assert res.status_code == 200, res.text
    return res.text, re.findall(r'rel="http://opds-spec.org/acquisition" href="([^"]+)"', res.text)


def test_series_lists_every_format_of_each_book(libs):  # noqa: F811
    epub_id, pdf_id, series_id = _epub_pdf_book(libs, "Ztest Formats")
    admin = _admin()
    book = next(c for c in admin.get(f"/api/series/{series_id}").json()["comics"] if c["id"] == epub_id)
    assert [f["type"] for f in book["book_formats"]] == ["EPUB", "PDF"]
    assert book["book_formats"][1]["comic_id"] == pdf_id and book["attachments"] == 0


def test_opds_offers_a_book_as_epub_only(libs):  # noqa: F811
    epub_id, pdf_id, series_id = _epub_pdf_book(libs, "Ztest Opdsbook")
    admin = _admin()
    text, links = _opds(admin, f"/opds/series/{series_id}")
    assert links == [f"/opds/comics/{epub_id}/file"]  # exactly one acquisition link: the EPUB
    assert "opds-pse/stream" not in text
    assert admin.get(f"/opds/comics/{pdf_id}/file").status_code == 404
    assert admin.get(f"/opds/comics/{epub_id}/file").status_code == 200


def test_opds_leaves_out_a_book_without_epub_and_keeps_comics(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        only_pdf = import_file(db, _pdf(libs / "Books" / "Ztest Pdfonly" / "Ztest Pdfonly.pdf"))
        db.commit()
        pdf_id, pdf_series = only_pdf.id, only_pdf.series_id
    series_id, ids, _ = _series_with(libs, "Ztest Opdscomic", numbers=(1,))
    admin = _admin()
    text, links = _opds(admin, f"/opds/series/{pdf_series}")
    assert f"urn:reallibrary:comic:{pdf_id}" not in text and not links
    text, links = _opds(admin, f"/opds/series/{series_id}")
    assert links == [f"/opds/comics/{ids[0]}/file"] and "opds-pse/stream" in text  # comics as before


def test_the_ai_may_put_the_given_name_first_unless_the_user_locked_the_author(libs, monkeypatch):  # noqa: F811
    from app import jobs
    from app.services.library import lock

    folder = libs / "Books" / "Ztest Order"
    with session_scope() as db:
        _books_lib(db, libs)
        a = import_file(db, _plain_epub(folder / "Kowalczyk Zqbor - Ztest Order One.epub"))
        b = import_file(db, _plain_epub(folder / "Kowalczyk Zqbor - Ztest Order Two.epub"))
        assert json.loads(a.creators_json) == {"author": ["Kowalczyk Zqbor"]}  # unsure: as written
        lock(b, "creators")  # the user's own author
        db.commit()
        a_id, b_id = a.id, b.id
    _ai(monkeypatch, {"writer": ["Zqbor Kowalczyk"], "confidence": 0.9})
    jobs.HANDLERS["ai_fill"](Ctx(), {})
    with session_scope() as db:
        assert json.loads(db.get(Comic, a_id).creators_json) == {"author": ["Zqbor Kowalczyk"]}
        assert json.loads(db.get(Comic, b_id).creators_json) == {"author": ["Kowalczyk Zqbor"]}
        assert db.get(Comic, b_id).meta_status == "ai"


def test_books_series_refuse_comicvine(libs):  # noqa: F811
    from tests.test_v0_28 import _epub

    with session_scope() as db:
        _books_lib(db, libs)
        book = import_file(db, _epub(libs / "Books" / "Ztest Nocv" / "Ztest Nocv.epub", "Ztest Nocv"))
        db.commit()
        sid = book.series_id
    admin = _admin()
    assert admin.get(f"/api/series/{sid}/releases").status_code == 400
    assert admin.post(f"/api/series/{sid}/describe", params={"source": "comicvine"}, headers=H).status_code == 400
    assert admin.post(f"/api/series/{sid}/describe-issues", headers=H).status_code == 400
