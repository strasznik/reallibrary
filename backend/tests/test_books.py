"""E-books (the "book" library kind), the manga volume format and libraries switched off / reordered."""

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.api.admin import LibraryIn, LibraryOrder, edit_library, order_libraries
from app.api.comics import ProgressIn, save_progress
from app.api.library import list_comics, list_libraries
from app.api.opds import _comic_entry
from app.db import get_engine, session_scope
from app.models import Comic, Library, ReadProgress, User
from app.services import books, organizer, scanner
from app.services.formats import detect_format
from app.services.library import add_books_library
from app.services.pages import cover_path
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


def _user(db) -> User:
    return db.scalar(select(User))


def _books_library(db, root: Path) -> Library:
    lib = db.scalar(select(Library).where(Library.kind == "book"))
    if lib is None:
        lib = Library(name="Books", path=str(root / "Books"), kind="book", sort_order=3)
        db.add(lib)
        db.flush()
    return lib


def _manga_library(db, root: Path) -> Library:
    lib = db.scalar(select(Library).where(Library.kind == "manga"))
    if lib is None:
        lib = Library(name="Manga", path=str(root / "Manga"), kind="manga", sort_order=1)
        db.add(lib)
        db.flush()
    return lib


# --- file readers ------------------------------------------------------------------------------

def test_epub_metadata_series_and_cover(tmp_path):
    path = bookfiles.make_epub(tmp_path / "mort.epub", "Mort", ["Terry Pratchett"], series="Discworld", index="4.0",
                               publisher="Gollancz", year=1987, language="en", description="Death takes an apprentice.",
                               isbn="978-0-552-13106-3")
    info = books.read_epub(path)
    assert (info.title, info.authors, info.publisher, info.year) == ("Mort", ["Terry Pratchett"], "Gollancz", 1987)
    assert (info.series, info.series_index, info.language, info.isbn) == ("Discworld", "4", "en", "9780552131063")
    assert info.description == "Death takes an apprentice."
    assert info.cover and info.cover.startswith(b"\xff\xd8") and info.page_count == 3 and len(info.spine) == 3


def test_epub_cover_named_through_a_page(tmp_path):
    path = bookfiles.make_epub(tmp_path / "old.epub", "Cover Page Book", ["A. Writer"], cover_in_xhtml=True, chapters=2)
    info = books.read_epub(path)
    assert info.cover and info.cover.startswith(b"\xff\xd8")
    assert info.page_count == 3  # the cover page counts as a chapter in the spine


def test_epub_broken_file_raises(tmp_path):
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"PK\x03\x04 not really a zip")
    with pytest.raises(books.BookError):
        books.read_epub(bad)
    make_cbz(tmp_path / "comic.epub")  # a picture archive without a package document
    with pytest.raises(books.BookError):
        books.read_epub(tmp_path / "comic.epub")


def test_mobi_exth_metadata_and_cover(tmp_path):
    path = bookfiles.make_mobi(tmp_path / "colour.mobi", "The Colour of Magic", "Terry Pratchett", publisher="Corgi",
                               year=1983, description="Rincewind runs.", isbn="0552124753")
    info = books.read_mobi(path)
    assert (info.title, info.authors, info.publisher, info.year) == ("The Colour of Magic", ["Terry Pratchett"], "Corgi", 1983)
    assert (info.description, info.isbn, info.language) == ("Rincewind runs.", "0552124753", "en")
    assert info.cover and info.cover.startswith(b"\xff\xd8")
    no_cover = books.read_mobi(bookfiles.make_mobi(tmp_path / "plain.azw3", "Plain", "Nobody", cover=False))
    assert no_cover.title == "Plain" and no_cover.cover is None
    (tmp_path / "x.mobi").write_bytes(b"TPZ0" + b"\0" * 100)
    with pytest.raises(books.BookError):
        books.read_mobi(tmp_path / "x.mobi")


def test_fb2_description_block(tmp_path):
    path = bookfiles.make_fb2(tmp_path / "master.fb2", "Мастер и Маргарита", [("Михаил", "Булгаков")], series="Классика",
                              index="2", year=1967, annotation="Роман о дьяволе в Москве.", publisher="Эксмо")
    info = books.read_fb2(path)
    assert info.title == "Мастер и Маргарита" and info.authors == ["Михаил Булгаков"]
    assert (info.series, info.series_index, info.year, info.language, info.publisher) == ("Классика", "2", 1967, "ru", "Эксмо")
    assert info.description == "Роман о дьяволе в Москве." and info.cover and info.cover.startswith(b"\xff\xd8")


def test_book_name_parsing():
    assert books.parse_book_name("Terry Pratchett - Mort (1987)") == ("Terry Pratchett", "Mort", 1987)
    assert books.parse_book_name("Mort") == (None, "Mort", None)
    assert books.parse_book_name("Vol 3 - Something") == (None, "Vol 3 - Something", None)  # digits: not an author


def test_placeholder_cover_is_an_image():
    data = books.placeholder_cover("A Very Long Book Title That Needs Wrapping Twice", "Some Author")
    assert data.startswith(b"\xff\xd8") and len(data) > 1000


# --- scanning a book library ----------------------------------------------------------------------

def test_scan_books_library(libs):  # noqa: F811
    root = libs / "Books"
    mort = bookfiles.make_epub(root / "Terry Pratchett" / "Discworld" / "Mort (1987).epub", "Mort", ["Terry Pratchett"],
                               series="Discworld", index="4", year=1987, description="Death takes an apprentice.")
    lone = bookfiles.make_epub(root / "Jane Doe" / "Lonely Book.epub", "Lonely Book", [], cover=False)
    colour = bookfiles.make_mobi(root / "Terry Pratchett" / "The Colour of Magic.mobi", "The Colour of Magic", "Terry Pratchett")
    fb2 = bookfiles.make_fb2(root / "Classics" / "Master.fb2", "Master", [("M.", "Bulgakov")], series="Classics", index="2")
    ignored = make_cbz(root / "Not a book.cbz").rename(root / "Not a book.tar")  # 0.51: a CBZ can be a book now
    with session_scope() as db:
        lib = _books_library(db, libs)
        found = {p for p, _ in scanner.walk_comics(Path(lib.path), scanner.library_exts(lib))}
        assert {mort, lone, colour, fb2} <= found and ignored not in found  # a plain TAR is no book

        c = scanner.process_file(db, lib, mort, mort.stat())
        assert c.format == "book" and c.meta_status == "ai_wait" and c.meta_source == "epub"  # 0.29: books wait for the AI (file name + AI)
        assert c.series_name == "Discworld" and c.number == "4" and c.title == "Mort" and c.year == 1987
        assert json.loads(c.creators_json) == {"author": ["Terry Pratchett"]}
        assert c.summary == "Death takes an apprentice." and c.language == "en"
        assert c.page_count == 3 and c.reading_direction == "ltr" and c.collected_status == "na"
        assert cover_path(c).exists() and c.cover_width == 480
        assert c.series is not None and c.series.name == "Discworld"
        # 1.3: a new book gets its tag when it is filed, by its cycle only when the cycle is a universe as a whole
        # (no hero tags guessed from a book title); then its automatic tags are decided
        from app.services.library import apply_default_tags

        assert [(t.kind, t.name) for t in c.tags] == [("tag", "Discworld")] and c.tags_defaulted
        assert apply_default_tags(db, c) is False

        c2 = scanner.process_file(db, lib, lone, lone.stat())
        assert c2.series_name == "Lonely Book" and c2.number is None  # its own series, like a one-shot
        assert json.loads(c2.creators_json) == {"author": ["Jane Doe"]}  # the author folder
        assert cover_path(c2).exists()  # placeholder cover

        c3 = scanner.process_file(db, lib, colour, colour.stat())
        assert c3.format == "book" and c3.meta_source == "mobi" and c3.title == "The Colour of Magic"
        assert c3.series_name == "The Colour of Magic" and c3.page_count == 1

        c4 = scanner.process_file(db, lib, fb2, fb2.stat())
        assert c4.series_name == "Classics" and c4.number == "2" and json.loads(c4.creators_json) == {"author": ["M. Bulgakov"]}

        # a sidecar written for the book is honoured, format stays "book"
        side = Path(str(mort) + ".comicvine.json")
        assert side.exists() and json.loads(side.read_text())["format"] == "book"


def test_dump_books_go_to_the_books_library(libs):  # noqa: F811
    dump_root = libs / "Dump"
    epub = bookfiles.make_epub(dump_root / "Some Novel.epub", "Some Novel", ["N. Author"])
    pdf_book = dump_root / "Books" / "Manual.pdf"
    pdf_book.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image

    Image.new("RGB", (100, 150), (10, 20, 30)).save(pdf_book, "PDF", title="The Manual", author="Doc Writer")
    pdf_comic = dump_root / "Issue 001.pdf"
    Image.new("RGB", (100, 150), (30, 20, 10)).save(pdf_comic, "PDF")
    with session_scope() as db:
        _books_library(db, libs)
        dump = organizer.dump_library(db)
        assert scanner.content_kind(dump, epub) == "book"
        assert scanner.content_kind(dump, pdf_book) == "book"
        assert scanner.content_kind(dump, pdf_comic) == "comic"
        c = import_file(db, epub)
        assert c.format == "book" and c.series_id is None  # Dump comics have no series
        item = organizer.propose(db, c)
        assert db.get(Library, item.library_id).kind == "book"
        b = import_file(db, pdf_book)
        assert b.format == "book" and b.title == "The Manual" and json.loads(b.creators_json) == {"author": ["Doc Writer"]}
        assert db.get(Library, organizer.propose(db, b).library_id).kind == "book"
        comic = import_file(db, pdf_comic)
        assert comic.format != "book"


def test_opds_entry_for_an_ebook_has_no_page_stream(libs):  # noqa: F811
    path = bookfiles.make_epub(libs / "Books" / "Feed" / "Feed Book.epub", "Feed Book", ["F. Author"])
    with session_scope() as db:
        _books_library(db, libs)
        c = import_file(db, path)
        entry = _comic_entry(c, "/opds", None)
        assert "application/epub+zip" in entry and "opds-pse/stream" not in entry
        assert "<name>F. Author</name>" in entry


def test_reading_position_is_kept_for_ebooks(libs):  # noqa: F811
    path = bookfiles.make_epub(libs / "Books" / "Pos" / "Position Book.epub", "Position Book", ["P. Author"], chapters=4)
    with session_scope() as db:
        _books_library(db, libs)
        c = import_file(db, path)
        user = _user(db)
        out = save_progress(c.id, ProgressIn(page=1, location="epubcfi(/6/4!/4/2/1:0)"), db, user)
        assert (out["page"], out["completed"], out["location"]) == (1, False, "epubcfi(/6/4!/4/2/1:0)")
        p = db.get(ReadProgress, (user.id, c.id))
        before = p.updated_at
        save_progress(c.id, ProgressIn(page=1, location="epubcfi(/6/4!/4/2/1:0)"), db, user)
        assert db.get(ReadProgress, (user.id, c.id)).updated_at == before  # nothing changed: no write
        out = save_progress(c.id, ProgressIn(page=3, location="epubcfi(/6/8!/4/20/1:0)", completed=True), db, user)
        assert out["completed"] is True and out["location"].startswith("epubcfi(/6/8")


# --- "Download to browser" for books -------------------------------------------------------------

def test_offline_manifest_of_an_epub_book_is_the_whole_file(libs):  # noqa: F811
    from fastapi import HTTPException

    from app.api.comics import offline_file, offline_manifest
    from app.services import offline

    path = bookfiles.make_epub(libs / "Books" / "Off" / "Offline Book.epub", "Offline Book", ["O. Author"], chapters=3)
    mobi = bookfiles.make_mobi(libs / "Books" / "Off" / "Offline Book.mobi", "Offline Book", "O. Author")
    with session_scope() as db:
        lib = _books_library(db, libs)
        c = scanner.process_file(db, lib, path, path.stat())
        user = _user(db)
        out = offline_manifest(c.id, db, user)
        # ready at once: no page bundle, no archive parsing, the file as it is
        assert out == {"state": "ready", "source": "original", "size": path.stat().st_size, "pages": []}
        assert not offline.bundle_path(c).exists() and c.id not in offline._BUILDS
        resp = offline_file(c.id, "original", db, user)
        assert Path(resp.path) == path and resp.media_type == "application/epub+zip"

        # download-only formats and attachments open in other apps: not offered
        m = scanner.process_file(db, lib, mobi, mobi.stat())
        assert offline.mode(m) is None
        with pytest.raises(HTTPException) as err:
            offline_manifest(m.id, db, user)
        assert err.value.status_code == 400
        m.format = "attachment"
        assert offline.mode(m) is None


def test_offline_manifest_of_a_pdf_book_is_a_page_bundle(libs):  # noqa: F811
    import time

    from PIL import Image

    from app.api.comics import offline_manifest
    from app.services import offline

    path = libs / "Books" / "Manuals" / "Manual.pdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    pages = [Image.new("RGB", (100, 150), (10 * i, 20, 30)) for i in range(4)]
    pages[0].save(path, "PDF", save_all=True, append_images=pages[1:], title="The Manual", author="Doc Writer")
    with session_scope() as db:
        lib = _books_library(db, libs)
        c = scanner.process_file(db, lib, path, path.stat())
        assert c.format == "book" and c.page_count == 4 and offline.mode(c) == "pages"
        user = _user(db)
        status = offline_manifest(c.id, db, user)
        for _ in range(200):
            if status["state"] != "preparing":
                break
            time.sleep(0.05)
            status = offline_manifest(c.id, db, user)
        assert status["state"] == "ready" and status["source"] == "bundle" and len(status["pages"]) == 4
        assert offline.bundle_path(c).exists()


# --- the manga volume format ---------------------------------------------------------------------

def test_manga_volume_format():
    kw = dict(filename_hint=None, comicinfo_format=None, cv_volume_issue_count=None, cv_volume_name=None)
    assert detect_format(page_count=190, number="1", number_kind="vol", manga=True, **kw) == "manga"
    assert detect_format(page_count=190, number="1", number_kind="vol", manga=False, **kw) == "tpb"
    assert detect_format(page_count=40, number="1", number_kind="vol", manga=True, **kw) == "manga"
    assert detect_format(page_count=20, number="12", number_kind="issue", manga=True, **kw) == "issue"  # a chapter
    assert detect_format(page_count=600, number="1", number_kind="vol", manga=True, **kw) == "omnibus"  # 3-in-1
    assert detect_format(page_count=190, number="1", number_kind="vol", manga=True,
                         **(kw | {"comicinfo_format": "Trade Paper Back"})) == "manga"


def test_scanned_manga_volume_and_sidecar_tpb_become_manga(libs):  # noqa: F811
    path = make_cbz(libs / "Manga" / "Berserk" / "Berserk v01 (2003).cbz", pages=12)
    with session_scope() as db:
        _manga_library(db, libs)
        c = import_file(db, path)
        assert c.format == "manga" and c.reading_direction == "rtl"
        # a sidecar written by an older version says "tpb": read again, it is a manga volume
        side = Path(str(path) + ".comicvine.json")
        data = json.loads(side.read_text())
        data["format"] = "tpb"
        side.write_text(json.dumps(data))
        lib = db.get(Library, c.library_id)
        c = scanner.process_file(db, lib, path, path.stat(), force=True)
        assert c.format == "manga"


def test_migration_turns_manga_tpbs_into_manga_volumes(libs):  # noqa: F811
    from app.migrations import _manga_format

    with session_scope() as db:
        lib = _manga_library(db, libs)
        a = import_file(db, make_cbz(libs / "Manga" / "Old" / "Old v01.cbz", pages=12))
        b = import_file(db, make_cbz(libs / "Manga" / "Old" / "Old v02.cbz", pages=12))
        a.format = b.format = "tpb"
        b.locked_fields_json = json.dumps(["format"])
        a_id, b_id = a.id, b.id
        assert lib.kind == "manga"
    with get_engine().begin() as conn:
        _manga_format(conn)
    with session_scope() as db:
        assert db.get(Comic, a_id).format == "manga"
        assert db.get(Comic, b_id).format == "tpb"  # chosen by hand: left alone


def test_switching_library_kind_switches_the_volume_format(libs):  # noqa: F811
    with session_scope() as db:
        lib = Library(name="Switch", path=str(libs / "Switch"), kind="comic", sort_order=7)
        db.add(lib)
        db.flush()
        Path(lib.path).mkdir(exist_ok=True)
        c = import_file(db, make_cbz(libs / "Switch" / "Thing v01.cbz", pages=12))
        c.format = "tpb"
        lib_id, cid = lib.id, c.id
        user = _user(db)
        edit_library(lib_id, LibraryIn(kind="manga"), db, user)
        assert db.get(Comic, cid).format == "manga" and db.get(Comic, cid).reading_direction == "rtl"
        edit_library(lib_id, LibraryIn(kind="comic"), db, user)
        assert db.get(Comic, cid).format == "tpb" and db.get(Comic, cid).reading_direction == "ltr"


# --- libraries switched off and reordered ----------------------------------------------------------

def test_disabled_library_is_hidden_and_order_is_kept(libs):  # noqa: F811
    with session_scope() as db:
        user = _user(db)
        lib = Library(name="Hidden", path=str(libs / "Hidden"), kind="comic", sort_order=8)
        db.add(lib)
        db.flush()
        Path(lib.path).mkdir(exist_ok=True)
        c = import_file(db, make_cbz(libs / "Hidden" / "Secret 001.cbz"))
        lib_id, cid = lib.id, c.id
        assert lib_id in {x["id"] for x in list_libraries(db, user)}
        assert cid in {x["id"] for x in list_comics(library_id=lib_id, limit=60, db=db, user=user)["items"]}
        assert lib in organizer.regular_libraries(db)

        edit_library(lib_id, LibraryIn(enabled=False), db, user)
        assert lib_id not in {x["id"] for x in list_libraries(db, user)}
        assert list_comics(library_id=lib_id, limit=60, db=db, user=user)["items"] == []
        assert cid not in {x["id"] for x in list_comics(q="Secret", limit=60, db=db, user=user)["items"]}
        assert lib not in organizer.regular_libraries(db)
        assert db.get(Comic, cid).missing is False  # rows and files untouched

        edit_library(lib_id, LibraryIn(enabled=True), db, user)
        assert lib_id in {x["id"] for x in list_libraries(db, user)}

        # the Dump cannot be switched off
        dump = organizer.dump_library(db)
        edit_library(dump.id, LibraryIn(enabled=False), db, user)
        assert db.get(Library, dump.id).enabled is True

        regular = [x for x in db.scalars(select(Library).where(Library.is_dump.is_(False)).order_by(Library.sort_order, Library.id))]
        reversed_ids = [x.id for x in reversed(regular)]
        order_libraries(LibraryOrder(ids=reversed_ids), db, user)
        shown = [x["id"] for x in list_libraries(db, user) if not x["is_dump"]]
        assert shown == [i for i in reversed_ids if db.get(Library, i).enabled]
        # ids left out keep their place after the listed ones
        order_libraries(LibraryOrder(ids=[reversed_ids[-1]]), db, user)
        shown = [x["id"] for x in list_libraries(db, user) if not x["is_dump"]]
        assert shown[0] == reversed_ids[-1]


def test_scan_job_skips_disabled_libraries(libs):  # noqa: F811
    from app import jobs

    with session_scope() as db:
        lib = Library(name="Off", path=str(libs / "Off"), kind="comic", sort_order=9, enabled=False)
        db.add(lib)
        db.flush()
        Path(lib.path).mkdir(exist_ok=True)
        make_cbz(libs / "Off" / "Unseen 001.cbz")
        lib_id = lib.id
    ctx = jobs.JobContext(10_001)
    jobs.HANDLERS["scan"](ctx, {"library_id": lib_id})
    with session_scope() as db:
        assert db.scalar(select(Comic).where(Comic.library_id == lib_id)) is None  # the disk was not read


def test_books_library_added_once_to_older_installs(libs):  # noqa: F811
    with session_scope() as db:
        for lib in db.scalars(select(Library).where(Library.kind == "book")):
            db.delete(lib)
        db.flush()
        root = libs / "older-install"  # its own folder: earlier tests leave a "Books" folder under `libs`
        (root / "ebooks").mkdir(parents=True, exist_ok=True)  # a user's own folder, another case: used as it is
        assert add_books_library(db, root / "Books") is True
        assert add_books_library(db, root / "Books") is False
        lib = db.scalar(select(Library).where(Library.kind == "book"))
        assert lib.name == "Books" and lib.enabled is True and Path(lib.path) == root / "ebooks"
        (root / "ebooks").rmdir()
        root.rmdir()
        db.delete(lib)
        db.flush()
        assert add_books_library(db, libs / "Books") is True
        assert Path(db.scalar(select(Library).where(Library.kind == "book")).path) == libs / "Books"
        assert lib.sort_order > max(x.sort_order for x in db.scalars(select(Library).where(Library.is_dump.is_(False), Library.id != lib.id)))
    with get_engine().begin() as conn:  # the column exists for older databases too
        assert "enabled" in {row[1] for row in conn.execute(text("PRAGMA table_info(libraries)"))}
        assert "location" in {row[1] for row in conn.execute(text("PRAGMA table_info(read_progress)"))}


def test_existing_folder_prefers_the_first_name_on_any_filesystem(tmp_path):
    from app.services.library import existing_folder

    for name in ("ebooks", "Books", "e-books"):  # the order a filesystem lists them in must not matter
        (tmp_path / name).mkdir()
    assert existing_folder(tmp_path, "Books", "books", "ebooks", "e-books") == tmp_path / "Books"
    assert existing_folder(tmp_path, "ebooks", "e-books") == tmp_path / "ebooks"
    assert existing_folder(tmp_path, "BOOKS") == tmp_path / "Books"
    assert existing_folder(tmp_path, "Comics") is None

def test_moved_collection_mount_rewrites_stored_paths(libs, tmp_path):  # noqa: F811
    """compose changed /comics -> /collection: paths in the database follow, files are not touched."""
    from app.models import OrganizeItem, TrashItem
    from app.services.maintenance import fix_moved_mount
    from app.settings_store import get_setting, set_setting

    old_root, new_root = tmp_path / "comics", tmp_path / "collection"
    (new_root / "library" / "Moved").mkdir(parents=True)
    (new_root / "dump").mkdir()
    (new_root / "library" / "Moved" / "Thing 001.cbz").write_bytes(b"x")
    with session_scope() as db:
        lib = Library(name="Moved", path=str(old_root / "library" / "Moved"), kind="comic", sort_order=12)
        db.add(lib)
        db.flush()
        c = Comic(path=str(old_root / "library" / "Moved" / "Thing 001.cbz"), library_id=lib.id, file_name="Thing 001.cbz",
                  file_ext=".cbz", series_name="Thing")
        db.add(c)
        db.add(TrashItem(original_path=str(old_root / "dump" / "x.cbz"), trash_path=str(old_root / "_Trash" / "x.cbz"),
                         file_name="x.cbz"))
        db.flush()
        db.add(OrganizeItem(comic_id=c.id, dest_path=str(old_root / "library" / "Moved" / "Thing 001.cbz")))
        old_trash = get_setting(db, "trash_path")
        set_setting(db, "trash_path", str(old_root / "_Trash"))
        lib_id, cid = lib.id, c.id
        assert fix_moved_mount(db, new_root / "library") >= 5
        assert db.get(Library, lib_id).path == str(new_root / "library" / "Moved")
        assert db.get(Comic, cid).path == str(new_root / "library" / "Moved" / "Thing 001.cbz")
        assert get_setting(db, "trash_path") == str(new_root / "_Trash")
        t = db.scalar(select(TrashItem).where(TrashItem.file_name == "x.cbz"))
        assert t.original_path == str(new_root / "dump" / "x.cbz") and t.trash_path == str(new_root / "_Trash" / "x.cbz")
        assert fix_moved_mount(db, new_root / "library") == 0  # done once; roots that exist are left alone
        # an old root that still exists is never rewritten
        other = Library(name="Still", path=str(tmp_path / "still" / "Lib"), kind="comic", sort_order=13)
        (tmp_path / "still" / "Lib").mkdir(parents=True)
        db.add(other)
        db.flush()
        assert fix_moved_mount(db, new_root / "library") == 0
        assert db.get(Library, other.id).path == str(tmp_path / "still" / "Lib")
        # leave nothing behind in the shared database: later trash tests use the default trash folder again
        set_setting(db, "trash_path", old_trash)
        for row in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == cid)):
            db.delete(row)
        db.delete(t)
        db.delete(db.get(Comic, cid))
        db.flush()
        db.delete(db.get(Library, lib_id))
        db.delete(other)
