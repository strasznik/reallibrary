"""One book, several files: other formats and attachments in the Books library, and the e-book formats added
next to EPUB/PDF/MOBI/FB2 (KEPUB, PRC/PDB, FB2.ZIP, DJVU, DOCX/ODT, HTML, TXT/RTF)."""

import io
import json
import sys
import zipfile
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.api.comics import (BookLinkIn, ProgressIn, SuggestionIn, answer_suggestion, book_candidates, get_comic,
                            link_to_book, make_main_file, save_progress, trash, unlink_from_book)
from app.api.library import list_comics
from app.api.opds import _comic_entry, _formats_of
from app.db import session_scope
from app.models import Comic, Library, ReadProgress, User
from app.services import book_files, books, duplicates, scanner
from app.services.comicinfo_writer import supported
from app.services.trash import restore_item
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _user(db) -> User:
    return db.scalar(select(User))


def _books(db, root: Path) -> Library:
    lib = db.scalar(select(Library).where(Library.kind == "book"))
    if lib is None:
        lib = Library(name="Books", path=str(root / "Books"), kind="book", sort_order=3)
        db.add(lib)
        db.flush()
    return lib


def _pdf(path: Path, title: str | None = None) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (100, 150), (10, 20, 30)).save(path, "PDF", **({"title": title} if title else {}))
    return path


def _file(path: Path, data: bytes = b"extras") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _scan(db, lib: Library, *paths: Path) -> list[Comic]:
    return [scanner.process_file(db, lib, p, p.stat()) for p in paths]


def _listed_ids(db, user, lib: Library) -> set[int]:
    return {c["id"] for c in list_comics(library_id=lib.id, limit=500, db=db, user=user)["items"]}


# --- file types ------------------------------------------------------------------------------------------------

def test_file_types_with_two_dots():
    assert books.file_ext("Master.fb2.zip") == ".fb2.zip" and books.file_stem("Master.fb2.zip") == "Master"
    assert books.file_ext("Book.KEPUB") == ".kepub" and books.file_stem("A.b.epub") == "A.b"
    assert books.file_ext("extras.zip") == ".zip" and ".zip" in books.ATTACHMENT_EXTS
    assert {".djvu", ".prc", ".pdb", ".kepub", ".fb2.zip", ".txt", ".rtf", ".docx", ".odt", ".html"} <= books.BOOK_EXTS
    assert ".kepub" not in books.DOWNLOAD_ONLY_EXTS and ".djvu" in books.DOWNLOAD_ONLY_EXTS


def test_new_formats_read_their_metadata(tmp_path):
    kepub = bookfiles.make_epub(tmp_path / "kobo.kepub", "Kobo Book", ["K. Writer"])
    assert books.read_book(kepub).title == "Kobo Book"

    fb2 = bookfiles.make_fb2(tmp_path / "inner.fb2", "Zipped", [("Z.", "Author")])
    zipped = tmp_path / "Zipped.fb2.zip"
    with zipfile.ZipFile(zipped, "w") as zf:
        zf.write(fb2, "inner.fb2")
    info = books.read_book(zipped)
    assert info.title == "Zipped" and info.authors == ["Z. Author"]

    prc = bookfiles.make_mobi(tmp_path / "palm.prc", "Palm Book", "P. Author")
    assert books.read_book(prc).title == "Palm Book"
    other_pdb = _file(tmp_path / "ereader.pdb", b"\0" * 100)
    assert books.read_book(other_pdb).source == "filename"  # not MOBI inside: the file name decides

    docx = tmp_path / "report.docx"
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr("docProps/core.xml",
                    '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"'
                    ' xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/">'
                    '<dc:title>Field Notes</dc:title><dc:creator>Ann Author</dc:creator>'
                    '<dcterms:created>2019-04-01T10:00:00Z</dcterms:created></cp:coreProperties>')
    info = books.read_book(docx)
    assert (info.title, info.authors, info.year) == ("Field Notes", ["Ann Author"], 2019)

    odt = tmp_path / "essay.odt"
    with zipfile.ZipFile(odt, "w") as zf:
        zf.writestr("meta.xml",
                    '<office:document-meta xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"'
                    ' xmlns:meta="urn:oasis:names:tc:opendocument:xmlns:meta:1.0"'
                    ' xmlns:dc="http://purl.org/dc/elements/1.1/"><office:meta><dc:title>An Essay</dc:title>'
                    '<meta:initial-creator>E. Writer</meta:initial-creator></office:meta></office:document-meta>')
    assert books.read_book(odt).authors == ["E. Writer"]

    page = _file(tmp_path / "page.html", b"<html><head><title>Saved &amp; Read</title></head><body>x</body></html>")
    assert books.read_book(page).title == "Saved & Read"
    assert books.read_book(_file(tmp_path / "notes.txt", b"plain")).source == "filename"
    assert books.read_book(_file(tmp_path / "broken.docx", b"not a zip")).source == "filename"  # never fails


def test_djvu_without_tools_still_gets_in(tmp_path, monkeypatch):
    monkeypatch.setattr(books.shutil, "which", lambda name: None)
    info = books.read_book(_file(tmp_path / "scan.djvu", b"AT&TFORM"))
    assert info.page_count == 1 and info.cover is None and info.source == "filename"


# --- grouping --------------------------------------------------------------------------------------------------

def test_same_name_other_type_is_one_book(libs):  # noqa: F811
    root = libs / "Books" / "Group Author"
    epub = bookfiles.make_epub(root / "Twin Book.epub", "Twin Book", ["Group Author"])
    pdf = _pdf(root / "Twin Book.pdf", "Twin Book")
    extras = _file(root / "Twin Book.zip")
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, fmt, att = _scan(db, lib, epub, pdf, extras)
        db.refresh(fmt)
        db.refresh(att)
        assert book.book_id is None and book.file_role == "" and book.series_id is not None
        assert (fmt.book_id, fmt.file_role, fmt.series_id) == (book.id, "format", None)
        assert (att.book_id, att.file_role, att.format, att.page_count) == (book.id, "attachment", "attachment", 0)
        listed = _listed_ids(db, user, lib)
        assert book.id in listed and fmt.id not in listed and att.id not in listed  # one card for the book
        from app.api.library import list_libraries

        count = next(x["comic_count"] for x in list_libraries(db, user) if x["id"] == lib.id)
        assert count == db.query(Comic).filter(Comic.library_id == lib.id, Comic.missing.is_(False),
                                               Comic.book_id.is_(None)).count()

        detail = get_comic(book.id, db, user)["book_files"]
        assert [f["id"] for f in detail["files"]] == [book.id, fmt.id, att.id]
        assert [f["role"] for f in detail["files"]] == ["book", "format", "attachment"]
        child = get_comic(att.id, db, user)["book_files"]
        assert child["book_id"] == book.id and child["role"] == "attachment"

        side = json.loads(Path(str(pdf) + ".comicvine.json").read_text())
        assert side["book"] == {"of": "Twin Book.epub", "role": "format", "label": None}
        assert not supported(att)  # an extras ZIP is never rewritten as a comic archive

        formats = _formats_of(db, [book])  # one query for the whole feed page
        assert [f.id for f in formats[book.id]] == [fmt.id]
        entry = _comic_entry(book, "/opds", None, formats.get(book.id))
        # 0.29: e-readers get a book as EPUB only: its PDF format and its attachment get no acquisition link
        assert f"/comics/{book.id}/file" in entry
        assert f"/comics/{fmt.id}/file" not in entry and f"/comics/{att.id}/file" not in entry
        assert f"/comics/{fmt.id}/file" not in _comic_entry(book, "/opds", None)  # nothing pre-loaded: no extra links

        assert not any(set(g) & {book.id, fmt.id, att.id} for _, g in duplicates_pairs(db))


def duplicates_pairs(db):
    duplicates.detect(db)
    from app.models import DuplicateMember

    groups: dict[int, list[int]] = {}
    for m in db.scalars(select(DuplicateMember)):
        groups.setdefault(m.group_id, []).append(m.comic_id)
    return [(k, v) for k, v in groups.items() if len(v) > 1]


def test_preferred_format_is_the_book_whatever_the_scan_order(libs):  # noqa: F811
    root = libs / "Books" / "Order Author"
    pdf = _pdf(root / "Order Book.pdf", "Order Book")
    extras = _file(root / "Order Book.zip")
    mobi = bookfiles.make_mobi(root / "Order Book.mobi", "Order Book", "Order Author")
    epub = bookfiles.make_epub(root / "Order Book.epub", "Order Book", ["Order Author"])
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        first_pdf, att, kindle, book = _scan(db, lib, pdf, extras, mobi, epub)  # the EPUB comes last
        for c in (first_pdf, att, kindle, book):
            db.refresh(c)
        assert book.book_id is None and book.series_id is not None
        assert {(c.book_id, c.file_role) for c in (first_pdf, kindle)} == {(book.id, "format")}
        assert att.book_id == book.id and first_pdf.series_id is None
        assert _listed_ids(db, user, lib) & {first_pdf.id, att.id, kindle.id, book.id} == {book.id}

        make_main_file(kindle.id, db, user)  # the user's choice is kept by later scans
        book_files.regroup(db, lib, root)
        assert kindle.book_id is None and book.book_id == kindle.id


def test_suggestions_wait_for_a_yes(libs):  # noqa: F811
    root = libs / "Books" / "Suggest Author"
    epub = bookfiles.make_epub(root / "Map Book.epub", "Map Book", ["Suggest Author"])
    maps = _pdf(root / "Map Book - maps.pdf", "Maps")
    audio = _file(root / "Reading.mp3")
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, pdf, mp3 = _scan(db, lib, epub, maps, audio)
        db.refresh(pdf)
        db.refresh(mp3)
        assert pdf.book_id is None and pdf.suggested_book_id == book.id  # its name starts with the book's
        assert mp3.book_id is None and mp3.suggested_book_id == book.id  # the only book in the folder
        detail = get_comic(book.id, db, user)["book_files"]
        assert {f["id"] for f in detail["suggested"]} == {pdf.id, mp3.id}
        assert get_comic(pdf.id, db, user)["book_files"]["suggested_for"]["id"] == book.id

        answer_suggestion(pdf.id, SuggestionIn(accept=True), db, user)
        assert (pdf.book_id, pdf.file_role) == (book.id, "attachment") and "book" in book_files.locked_fields(pdf)
        answer_suggestion(mp3.id, SuggestionIn(accept=False), db, user)
        assert mp3.book_id is None and mp3.suggested_book_id is None
        book_files.regroup(db, lib, root)
        assert mp3.suggested_book_id is None  # dismissed: not suggested again
        assert mp3.id in _listed_ids(db, user, lib)  # a loose attachment is listed on its own


def test_link_by_hand_unlink_and_main_file(libs):  # noqa: F811
    root = libs / "Books" / "Hand Author"
    a = bookfiles.make_epub(root / "Hand Book.epub", "Hand Book", ["Hand Author"])
    b = bookfiles.make_mobi(root / "Hand Book (Kindle edition).mobi", "Hand Book", "Hand Author")
    other = bookfiles.make_epub(root / "Other Book.epub", "Other Book", ["Hand Author"])
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, kindle, stranger = _scan(db, lib, a, b, other)
        assert kindle.book_id is None  # another name: names alone do not link it
        cands = {c["id"] for c in book_candidates(book.id, "files", "", db, user)}
        assert kindle.id in cands and book.id not in cands
        with pytest.raises(HTTPException):
            link_to_book(kindle.id, BookLinkIn(book_id=kindle.id, role="format"), db, user)

        link_to_book(kindle.id, BookLinkIn(book_id=book.id, role="format"), db, user)
        assert (kindle.book_id, kindle.file_role, kindle.series_id) == (book.id, "format", None)

        make_main_file(kindle.id, db, user)
        assert kindle.book_id is None and kindle.series_id is not None
        assert (book.book_id, book.file_role, book.series_id) == (kindle.id, "format", None)
        assert get_comic(kindle.id, db, user)["book_files"]["files"][0]["id"] == kindle.id

        unlink_from_book(book.id, db, user)
        assert book.book_id is None and book.series_id is not None and "book" in book_files.locked_fields(book)
        book_files.regroup(db, lib, root)
        assert book.book_id is None  # locked by hand: the names do not link it back
        assert stranger.book_id is None


def test_trash_with_files_and_heir(libs):  # noqa: F811
    root = libs / "Books" / "Trash Author"
    epub = bookfiles.make_epub(root / "Heir Book.epub", "Heir Book", ["Trash Author"])
    pdf = _pdf(root / "Heir Book.pdf", "Heir Book")
    extras = _file(root / "Heir Book.zip")
    gone = bookfiles.make_epub(root / "Gone Book.epub", "Gone Book", ["Trash Author"])
    gone_pdf = _pdf(root / "Gone Book.pdf", "Gone Book")
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, fmt, att, g_book, g_pdf = _scan(db, lib, epub, pdf, extras, gone, gone_pdf)
        db.refresh(g_pdf)
        assert g_pdf.book_id == g_book.id

        trash(book.id, False, db, user)  # the book alone: its PDF takes its place, the ZIP follows it
        db.refresh(fmt)
        db.refresh(att)
        assert fmt.book_id is None and fmt.file_role == "" and fmt.series_id is not None
        assert att.book_id == fmt.id
        assert fmt.id in _listed_ids(db, user, lib)

        out = trash(g_book.id, True, db, user)  # with its files: both go
        assert out["with_files"] == 1
        db.refresh(g_pdf)
        assert g_pdf.trashed and not gone_pdf.exists()

        from app.models import TrashItem

        item = db.scalar(select(TrashItem).where(TrashItem.comic_id == book.id))
        restored = restore_item(db, item)  # back in: the EPUB is the preferred format, it is the book again
        db.refresh(restored)
        db.refresh(fmt)
        db.refresh(att)
        assert restored.book_id is None and restored.series_id is not None
        assert (fmt.book_id, fmt.file_role, fmt.series_id) == (restored.id, "format", None)
        assert att.book_id == restored.id


def test_missing_book_hands_over_on_scan(libs):  # noqa: F811
    root = libs / "Books" / "Missing Author"
    epub = bookfiles.make_epub(root / "Vanish.epub", "Vanish", ["Missing Author"])
    pdf = _pdf(root / "Vanish.pdf", "Vanish")
    with session_scope() as db:
        lib = _books(db, libs)
        book, fmt = _scan(db, lib, epub, pdf)
        epub.unlink()
        scanner.scan_library(db, lib)
        db.refresh(fmt)
        assert book.missing and fmt.book_id is None and fmt.series_id is not None


def test_links_by_hand_come_back_from_sidecars(libs):  # noqa: F811
    root = libs / "Books" / "Restore Author"
    epub = bookfiles.make_epub(root / "Kept Book.epub", "Kept Book", ["Restore Author"])
    bonus = _file(root / "Bonus material.7z")
    other = bookfiles.make_epub(root / "Second Book.epub", "Second Book", ["Restore Author"])
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, extra, second = _scan(db, lib, epub, bonus, other)
        link_to_book(extra.id, BookLinkIn(book_id=book.id, role="attachment", label="Maps and art"), db, user)
        ids = [book.id, extra.id, second.id]
    with session_scope() as db:  # the database forgets the files ...
        for comic_id in ids:
            db.delete(db.get(Comic, comic_id))
    with session_scope() as db:  # ... and a rescan meets the attachment before its book
        lib = _books(db, libs)
        extra2, book2 = _scan(db, lib, bonus, epub)
        db.refresh(extra2)
        assert (extra2.book_id, extra2.file_role, extra2.attachment_label) == (book2.id, "attachment", "Maps and art")
        assert "book" in book_files.locked_fields(extra2)


def test_reading_another_format_marks_the_book_read(libs):  # noqa: F811
    root = libs / "Books" / "Read Author"
    epub = bookfiles.make_epub(root / "Read Book.epub", "Read Book", ["Read Author"])
    pdf = _pdf(root / "Read Book.pdf", "Read Book")
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, fmt = _scan(db, lib, epub, pdf)
        save_progress(fmt.id, ProgressIn(page=0, completed=True), db, user)
        assert db.get(ReadProgress, (user.id, book.id)).completed
        assert db.get(ReadProgress, (user.id, fmt.id)).completed  # each file keeps its own progress


def test_dump_takes_documents_only_from_dump_books(libs):  # noqa: F811
    dump_root = libs / "Dump"
    readme = _file(dump_root / "Some release" / "readme.txt", b"thanks")
    doc = _file(dump_root / "Books" / "Story.txt", b"Once upon a time")
    zipped = dump_root / "Books" / "Packed.fb2.zip"
    with zipfile.ZipFile(zipped, "w") as zf:
        zf.writestr("Packed.fb2", bookfiles.make_fb2(dump_root / "tmp.fb2", "Packed", [("P.", "Acker")]).read_bytes())
    (dump_root / "tmp.fb2").unlink()
    with session_scope() as db:
        _books(db, libs)
        from app.services.organizer import dump_library

        dump = dump_library(db)
        found = {p for p, _ in scanner.library_files(dump, Path(dump.path))}
        assert readme not in found and doc in found and zipped in found
        assert scanner.content_kind(dump, zipped) == "book"
        c = import_file(db, zipped)
        assert c.file_ext == ".fb2.zip" and c.title == "Packed" and c.format == "book"


def test_attachment_types_never_open_the_file(libs, monkeypatch):  # noqa: F811
    root = libs / "Books" / "Closed Author"
    flac = _file(root / "Audio.flac", b"not really audio")

    def boom(*a, **k):
        raise AssertionError("an attachment must not be read")

    monkeypatch.setattr(scanner, "read_book", boom)
    with session_scope() as db:
        lib = _books(db, libs)
        (c,) = _scan(db, lib, flac)
        assert c.format == "attachment" and c.file_role == "attachment" and c.error is None and c.title == "Audio"


def test_upload_names_keep_both_dots():
    assert books.file_stem("x.fb2.zip") + " (2)" + books.file_ext("x.fb2.zip") == "x (2).fb2.zip"


def test_pdf_attachment_bytes_are_untouched(libs):  # noqa: F811
    root = libs / "Books" / "Bytes Author"
    epub = bookfiles.make_epub(root / "Byte Book.epub", "Byte Book", ["Bytes Author"])
    extras = _file(root / "Byte Book.zip", io.BytesIO(b"PK" + b"\0" * 50).getvalue())
    before = extras.read_bytes()
    with session_scope() as db:
        lib = _books(db, libs)
        _scan(db, lib, epub, extras)
    assert extras.read_bytes() == before


def test_upload_kind_follows_the_choice_and_corrects_what_cannot_be(libs):  # noqa: F811
    from app.api.manage import UPLOAD_FOLDERS, upload_kind
    from app.services.organizer import dump_library

    assert upload_kind("Saga 01.cbz", "manga") == ("manga", None)
    assert upload_kind("Saga 01.cbz", "auto") == ("auto", None)
    # 0.51: a comic archive may be a book; a plain archive never is
    assert upload_kind("Saga 01.cbz", "book") == ("book", None)
    assert upload_kind("Saga 01.cbr", "book") == ("book", None)
    assert upload_kind("Saga 01.zip", "book") == ("auto", "comic_only")
    assert upload_kind("Saga 01.rar", "book") == ("auto", "comic_only")
    assert upload_kind("Novel.mobi", "comic") == ("book", "ebook_only")
    assert upload_kind("Poems.fb2.zip", "manga") == ("book", "ebook_only")
    assert upload_kind("Notes.docx", "auto") == ("book", None)  # a document lands where it is seen
    assert upload_kind("Notes.txt", "artbook") == ("book", "document")
    assert upload_kind("Art.pdf", "artbook") == ("artbook", None) and upload_kind("Story.epub", "comic") == ("comic", None)
    with session_scope() as db:
        dump = dump_library(db)
        for kind, want in (("comic", "comic"), ("manga", "manga"), ("artbook", "artbook"), ("book", "book")):
            path = Path(dump.path) / UPLOAD_FOLDERS[kind] / "x.pdf"
            assert scanner.content_kind(dump, path) == want  # the folder makes the chosen kind stick


# --- fixes -----------------------------------------------------------------------------------------------

def _comics_lib(db) -> Library:
    return db.scalar(select(Library).where(Library.name == "Comics"))


def test_rar_attachment_is_never_converted_nor_rewritten(libs):  # noqa: F811
    from app.api.admin import ConvertIn, convertible, start_conversion
    from app.api.comics import write_comicinfo
    from app.services.comicinfo_writer import WriteError, comic_archive_clause, convert_to_cbz, is_comic_archive

    root = libs / "Books" / "Rar Author"
    epub = bookfiles.make_epub(root / "Rar Book.epub", "Rar Book", ["Rar Author"])
    rar = _file(root / "Rar Book.rar", b"Rar!\x1a\x07\x00 not a comic")
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, att = _scan(db, lib, epub, rar)
        db.refresh(att)
        assert (att.format, att.file_ext, att.book_id) == ("attachment", ".rar", book.id)
        cbr = Comic(path=str(libs / "Comics" / "Rar" / "Issue 001.cbr"), library_id=_comics_lib(db).id,
                    file_name="Issue 001.cbr", file_ext=".cbr", format="issue", series_name="Rar")
        db.add(cbr)
        db.flush()

        offered = {c["id"] for c in convertible(db, user)}
        assert att.id not in offered and cbr.id in offered  # comics are still offered
        with pytest.raises(HTTPException) as exc:
            start_conversion(ConvertIn(comic_ids=[att.id]), db, user)
        assert exc.value.status_code == 400
        with pytest.raises(HTTPException) as exc:
            write_comicinfo(att.id, db, user)
        assert exc.value.status_code == 400
        with pytest.raises(WriteError):
            convert_to_cbz(db, att)
        assert not is_comic_archive(att) and not is_comic_archive(book) and is_comic_archive(cbr)
        selected = set(db.scalars(select(Comic.id).where(Comic.id.in_([att.id, cbr.id]), comic_archive_clause())))
        assert selected == {cbr.id}  # what the write_comicinfo job picks
        # a stray RAR the user turned into a book format: the Books library still keeps it out
        att.format = "book"
        assert not is_comic_archive(att)
        db.delete(cbr)
    assert rar.read_bytes().startswith(b"Rar!")


def test_watcher_takes_what_each_library_holds():
    from types import SimpleNamespace

    from app.watcher import _interesting

    libraries = [SimpleNamespace(id=1, name="Books", path="/lib/Books", kind="book", is_dump=False),
                 SimpleNamespace(id=2, name="Comics", path="/lib/Comics", kind="comic", is_dump=False)]

    def seen(path: str) -> bool:
        return _interesting(None, path, libraries)

    assert seen("/lib/Books/Author/Title/map.jpg") and seen("/lib/Books/Author/Reading.mp3")
    assert seen("/lib/Books/Author/Notes.txt") and seen("/lib/Books/Author/Page.html")
    assert seen("/lib/Books/Author/Title.fb2.zip") and seen("/lib/Books/J.R.R. Tolkien")
    assert not seen("/lib/Books/Author/Title/cover.jpg")  # a Calibre cover is not a book file
    assert not seen("/lib/Books/Author/info.nfo") and not seen("/lib/Books/Author/Title.epub.part")
    assert seen("/lib/Comics/Marvel/x.cbz") and seen("/lib/Comics/Marvel/Spider-Man Vol. 1")
    assert not seen("/lib/Comics/Marvel/page.jpg") and not seen("/lib/Comics/Marvel/readme.txt")
    assert seen("/elsewhere/x.cbz") and not seen("/elsewhere/x.jpg")  # no library: the old rule


def test_replace_follows_the_kind_of_file(libs, tmp_path):  # noqa: F811
    from app.services.archive import ArchiveError
    from app.services.replace import replace_file
    from tests.test_trash_and_dump import make_cbz

    root = libs / "Books" / "Replace Author"
    epub = bookfiles.make_epub(root / "Swap Book.epub", "Swap Book", ["Replace Author"])
    pdf = _pdf(root / "Swap Book.pdf", "Swap Book")
    extras = _file(root / "Swap Book.zip", b"PK old extras")
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, fmt, att = _scan(db, lib, epub, pdf, extras)
        db.add(ReadProgress(user_id=user.id, comic_id=book.id, page=0, location="epubcfi(/6/2)"))
        db.flush()

        # an attachment: another attachment-type file, never opened; an e-book is refused
        with pytest.raises(ArchiveError):
            replace_file(db, att, bookfiles.make_epub(tmp_path / "x.epub", "X", ["Y"]))
        new_audio = _file(tmp_path / "anything.mp3", b"ID3 audio")
        replace_file(db, att, new_audio)
        assert (att.file_name, att.file_ext, att.format, att.page_count) == ("Swap Book.mp3", ".mp3", "attachment", 0)
        assert att.book_id == book.id and not extras.exists() and (root / "Swap Book.mp3").exists()

        # a book: an e-book the app can read; a comic archive or a broken file is refused
        with pytest.raises(ArchiveError):
            replace_file(db, book, make_cbz(tmp_path / "x.cbz"))
        with pytest.raises(books.BookError):
            replace_file(db, book, _file(tmp_path / "broken.epub", b"not a zip"))
        with pytest.raises(ArchiveError):
            replace_file(db, book, _file(tmp_path / "empty.txt", b""))
        assert epub.exists()
        book_id = book.id
        replace_file(db, book, bookfiles.make_mobi(tmp_path / "new.mobi", "Swap Book", "Replace Author"))
        assert (book.id, book.file_name, book.file_ext, book.format) == (book_id, "Swap Book.mobi", ".mobi", "book")
        assert book.title == "Swap Book" and db.get(ReadProgress, (user.id, book.id)).location == "epubcfi(/6/2)"
        db.refresh(fmt)
        # regrouped after the swap: the PDF is now the preferred format of the folder, the MOBI one of its formats
        assert fmt.book_id is None and (book.book_id, book.file_role) == (fmt.id, "format")
        assert att.book_id == fmt.id

        # a comic keeps the comic rules
        comic_path = make_cbz(libs / "Comics" / "Swap" / "Swap 001.cbz")
        comic = scanner.process_file(db, _comics_lib(db), comic_path, comic_path.stat())
        with pytest.raises(ArchiveError):
            replace_file(db, comic, bookfiles.make_mobi(tmp_path / "y.mobi", "Y", "Z"))
        replace_file(db, comic, make_cbz(tmp_path / "better.cbz", pages=4))
        assert comic.page_count == 4 and comic.file_name == "Swap 001.cbz"


def test_cover_pictures_are_not_book_files(libs):  # noqa: F811
    root = libs / "Books" / "Calibre Author" / "Calibre Book (12)"
    epub = bookfiles.make_epub(root / "Calibre Book.epub", "Calibre Book", ["Calibre Author"])
    from PIL import Image

    for name in ("cover.jpg", "Cover-large.PNG", "folder.jpg", "thumbnail.webp", "cover_2.jpeg"):
        Image.new("RGB", (10, 10)).save(root / name)
    _file(root / "metadata.opf", b"<package/>")
    art = _file(root / "Map of the world.jpg", b"\xff\xd8\xff map")
    with session_scope() as db:
        lib = _books(db, libs)
        for name in ("cover.jpg", "Cover-large.PNG", "folder.jpg", "thumbnail.webp", "cover_2.jpeg"):
            assert not scanner.is_library_file(lib, root / name)
        assert scanner.is_library_file(lib, art) and scanner.is_library_file(lib, root / "Covers of the world.jpg")
        scanner.scan_paths(db, [lib], [root])
        rows = {c.file_name: c for c in db.scalars(select(Comic).where(Comic.path.startswith(str(root) + "/")))}
        assert set(rows) == {"Calibre Book.epub", "Map of the world.jpg"}
        assert rows["Map of the world.jpg"].suggested_book_id == rows["Calibre Book.epub"].id
    assert epub.exists()


def test_book_candidates_put_the_same_folder_first(libs, monkeypatch):  # noqa: F811
    import app.api.comics as comics_api

    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        for i in range(5):  # older rows elsewhere in the library: a single LIMIT would read only these
            name = f"Aaa Elsewhere {i}.epub"
            db.add(Comic(path=str(libs / "Books" / "Elsewhere" / name), library_id=lib.id, file_name=name,
                         file_ext=".epub", format="book", title=f"Aaa {i}", series_name=f"Aaa {i}"))
        db.flush()
        root = libs / "Books" / "Candidate Author"
        main = bookfiles.make_epub(root / "Cand Book.epub", "Cand Book", ["Candidate Author"])
        sibling = bookfiles.make_mobi(root / "Zzz Kindle edition.mobi", "Zzz", "Candidate Author")
        book, near = _scan(db, lib, main, sibling)
        monkeypatch.setattr(comics_api, "CANDIDATE_LIMIT", 2)
        rows = book_candidates(book.id, "files", "", db, user)
        assert rows[0]["id"] == near.id and len(rows) == 3  # the sibling, then two from elsewhere
        for c in db.scalars(select(Comic).where(Comic.file_name.like("Aaa Elsewhere %"))):
            db.delete(c)


def test_scans_link_each_folder_once(libs, monkeypatch):  # noqa: F811
    root = libs / "Books" / "Flat Author"
    files = [bookfiles.make_epub(root / "Flat A.epub", "Flat A", ["Flat Author"]), _pdf(root / "Flat A.pdf", "Flat A"),
             bookfiles.make_epub(root / "Flat B.epub", "Flat B", ["Flat Author"]), _file(root / "Flat B.zip")]
    calls: dict[Path, int] = {}
    real = book_files.regroup

    def counting(db, library, folder):
        calls[folder] = calls.get(folder, 0) + 1
        return real(db, library, folder)

    monkeypatch.setattr(book_files, "regroup", counting)
    with session_scope() as db:
        lib = _books(db, libs)
        scanner.scan_library(db, lib)
        assert calls[root] == 1 and all(n == 1 for n in calls.values())
        rows = {c.file_name: c for c in db.scalars(select(Comic).where(Comic.path.startswith(str(root) + "/")))}
        assert rows["Flat A.pdf"].book_id == rows["Flat A.epub"].id
        assert rows["Flat B.zip"].book_id == rows["Flat B.epub"].id
        assert rows["Flat A.epub"].book_id is None and rows["Flat B.epub"].book_id is None

        late = _file(root / "Flat A.zip")  # the watcher: one batch, one regroup for the folder
        calls.clear()
        scanner.scan_paths(db, [lib], [late, files[0]])
        assert calls == {root: 1}
        db.refresh(rows["Flat A.epub"])
        assert db.scalar(select(Comic.book_id).where(Comic.path == str(late))) == rows["Flat A.epub"].id


def test_make_main_moves_the_suggestions_along(libs):  # noqa: F811
    root = libs / "Books" / "Main Author"
    epub = bookfiles.make_epub(root / "Main Book.epub", "Main Book", ["Main Author"])
    pdf = _pdf(root / "Main Book.pdf", "Main Book")
    maps = _file(root / "Main Book - maps.zip")
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, fmt, extra = _scan(db, lib, epub, pdf, maps)
        db.refresh(extra)
        assert extra.suggested_book_id == book.id
        make_main_file(fmt.id, db, user)
        db.refresh(extra)
        assert extra.suggested_book_id == fmt.id


def test_a_longer_title_is_another_book_not_an_attachment(libs):  # noqa: F811
    assert not book_files._prefixed("foundation and empire", "foundation")
    for name in ("foundation - maps", "foundation – maps", "foundation (audio)", "foundation [extras]",
                 "foundation_extras", "foundation.maps", "foundation  - maps", "foundation-maps"):
        assert book_files._prefixed(name, "foundation"), name
    root = libs / "Books" / "Asimov Test"
    first = bookfiles.make_epub(root / "Foundation.epub", "Foundation", ["Asimov Test"])
    second = bookfiles.make_epub(root / "Foundation and Empire.epub", "Foundation and Empire", ["Asimov Test"])
    kindle = bookfiles.make_mobi(root / "Foundation - Kindle.mobi", "Foundation", "Asimov Test")
    maps = _pdf(root / "Foundation - maps.pdf", "Maps")
    audio = _file(root / "Foundation (audio).mp3")
    with session_scope() as db:
        lib = _books(db, libs)
        book, other, mobi, pdf, mp3 = _scan(db, lib, first, second, kindle, maps, audio)
        for c in (other, mobi, pdf, mp3):
            db.refresh(c)
        assert other.suggested_book_id is None and other.book_id is None  # a book of its own
        assert mobi.suggested_book_id is None  # an e-book is never an attachment
        assert pdf.suggested_book_id == book.id and mp3.suggested_book_id == book.id


def test_attachment_is_not_an_editable_format(libs):  # noqa: F811
    from app.api.comics import BulkEdit, ComicEdit, bulk_edit, edit_comic
    from app.models import EDITABLE_FORMATS

    assert "attachment" not in EDITABLE_FORMATS and "book" in EDITABLE_FORMATS
    root = libs / "Books" / "Edit Author"
    epub = bookfiles.make_epub(root / "Edit Book.epub", "Edit Book", ["Edit Author"])
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        (book,) = _scan(db, lib, epub)
        with pytest.raises(HTTPException) as exc:
            edit_comic(book.id, ComicEdit(format="attachment"), db, user)
        assert exc.value.status_code == 400
        with pytest.raises(HTTPException) as exc:
            bulk_edit(BulkEdit(comic_ids=[book.id], format="attachment"), db, user)
        assert exc.value.status_code == 400
        assert book.format == "book"


def test_double_extensions_follow_the_library(libs):  # noqa: F811
    from tests.test_trash_and_dump import make_cbz

    comic_path = make_cbz(libs / "Comics" / "Odd" / "Poems.fb2.zip")
    fb2 = bookfiles.make_fb2(libs / "tmp-poems.fb2", "Poems", [("P.", "Oet")])
    book_path = libs / "Books" / "Odd Author" / "Poems.fb2.zip"
    book_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(book_path, "w") as zf:
        zf.writestr("Poems.fb2", fb2.read_bytes())
    fb2.unlink()
    with session_scope() as db:
        books_lib, comics_lib = _books(db, libs), _comics_lib(db)
        assert scanner.library_file_ext(comics_lib, "Poems.fb2.zip") == ".zip"
        assert scanner.library_file_ext(books_lib, "Poems.fb2.zip") == ".fb2.zip"
        assert scanner.is_library_file(comics_lib, comic_path) and scanner.is_library_file(books_lib, book_path)
        assert not scanner.is_library_file(comics_lib, comic_path.with_name("Poems.fb2"))
        comic = scanner.process_file(db, comics_lib, comic_path, comic_path.stat())
        assert comic.file_ext == ".zip" and comic.format != "book" and comic.page_count == 3 and comic.error is None
        book = scanner.process_file(db, books_lib, book_path, book_path.stat())
        assert book.file_ext == ".fb2.zip" and book.format == "book" and book.title == "Poems"


def test_language_job_skips_ebooks_it_cannot_render(libs, monkeypatch):  # noqa: F811
    from app import jobs

    root = libs / "Books" / "Lang Author"
    docx = root / "Paper.docx"
    docx.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(docx, "w") as zf:
        zf.writestr("docProps/core.xml", "<x/>")
    pdf = _pdf(root / "Scan.pdf", "Scan")
    with session_scope() as db:
        lib = _books(db, libs)
        doc, scan = _scan(db, lib, docx, pdf)
        doc.language = scan.language = None
    seen: list[str] = []

    def fake_pages(comic, picks, size):
        seen.append(comic.file_name)
        raise OSError("stop here")  # the job logs and moves on; only the selection matters

    monkeypatch.setattr("app.services.pages.read_pages_direct", fake_pages)
    jobs._detect_language(jobs.JobContext(0), {})
    assert "Scan.pdf" in seen and "Paper.docx" not in seen


def test_full_cover_of_an_ebook_and_an_attachment(libs):  # noqa: F811
    from app.api.comics import get_cover_full

    root = libs / "Books" / "Zoom Author"
    epub = bookfiles.make_epub(root / "Zoom Book.epub", "Zoom Book", ["Zoom Author"])
    extras = _file(root / "Zoom Book.zip")
    with session_scope() as db:
        lib = _books(db, libs)
        user = _user(db)
        book, att = _scan(db, lib, epub, extras)
        full = get_cover_full(book.id, db, user)
        assert full.status_code == 200 and full.body[:3] == b"\xff\xd8\xff"  # the EPUB's own cover, full size
        placeholder = get_cover_full(att.id, db, user)
        assert placeholder.status_code == 200 and placeholder.media_type == "image/webp"  # the stored placeholder
