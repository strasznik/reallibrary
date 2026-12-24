"""Where a book's names come from and how sure they are: the ``metadata.opf`` a library manager puts beside a book
(services/book_opf.py), names that only a guess of the file name gave (``library.unsure_fields``) and who may replace
them, the packages of old e-books. Invented names only."""

import json
import sys
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import create_engine, inspect, select, text

from app import settings_store
from app.api.common import comic_detail
from app.db import session_scope
from app.models import Base, Comic, OrganizeItem
from app.services import ai_fill, book_authors, book_opf, books, isbn_lookup, scanner, sidecar
from app.services.ai import _context
from app.services.library import cleanup_empty_series, lock, mark_unsure, save_sidecar, unsure_fields
from tests.test_file_safety_0_26 import _books_lib
from tests.test_trash_and_dump import import_file, libs  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402

GUESS = "Zqbor Qadam - Zqviet Rooms"  # both sides may be people, nobody listed: the first one is taken


@pytest.fixture
def folder(libs):  # noqa: F811
    """A folder of the Books library, its books gone after the test."""
    with session_scope() as db:
        made = Path(_books_lib(db, libs).path) / "zqguesses"
        sidecars = settings_store.get_setting(db, "write_sidecars")
    made.mkdir(parents=True, exist_ok=True)
    yield made
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.path.like(f"{made}%"))):
            for item in db.scalars(select(OrganizeItem).where(OrganizeItem.comic_id == comic.id)):
                db.delete(item)
            db.delete(comic)
        db.flush()
        cleanup_empty_series(db)
        book_authors.prune(db)
        settings_store.set_setting(db, "write_sidecars", sidecars)
    for path in sorted(made.rglob("*"), reverse=True):
        path.unlink() if path.is_file() else path.rmdir()


def _scan(path: Path) -> Path:
    """A scanned PDF that says nothing about itself (the library's default title would be the file's name)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (60, 90), (10, 20, 30)).save(path, "PDF", title="", producer=str(path.name))
    return path


def _names(comic: Comic) -> tuple:
    return comic.title, book_authors.book_names(comic)


def _reread(db, comic: Comic) -> Comic:
    path = Path(comic.path)
    path.write_bytes(path.read_bytes() + b"\n")  # another file: the scan reads it again
    return scanner.process_file(db, comic.library, path, path.stat())


# --- a guess and who may replace it --------------------------------------------------------------------------------------

def test_a_guess_is_marked_and_a_clear_name_is_not(folder):
    with session_scope() as db:
        guess = import_file(db, _scan(folder / f"{GUESS}.pdf"))
        assert _names(guess) == ("Zqviet Rooms", ["Zqbor Qadam"])
        assert unsure_fields(guess) == {"creators", "title"}
        assert comic_detail(guess, None, None, None)["unsure_fields"] == ["creators", "title"]
        assert json.loads(_context(guess))["known_metadata"]["guesses"] == ["creators", "title"]
        clear = import_file(db, _scan(folder / "Adam Zornicki - Zqviet Rooms.pdf"))
        assert unsure_fields(clear) == set() and clear.unsure_fields_json is None


def test_a_title_that_is_the_files_name_knows_no_more(folder):
    """Many programs write the file's name as the title."""
    with session_scope() as db:
        path = folder / f"{GUESS}.pdf"
        Image.new("RGB", (60, 90)).save(path, "PDF", title=GUESS)
        comic = import_file(db, path)
        assert _names(comic) == (GUESS, ["Zqbor Qadam"]) and unsure_fields(comic) == {"creators", "title"}
        clear = folder / "Adam Zornicki - Zqviet Rooms.pdf"
        Image.new("RGB", (60, 90)).save(clear, "PDF", title="Adam Zornicki - Zqviet Rooms")
        assert _names(import_file(db, clear)) == ("Zqviet Rooms", ["Adam Zornicki"])


def test_what_the_user_types_is_no_guess(folder):
    with session_scope() as db:
        comic = import_file(db, _scan(folder / "Zqbor Qowner - Zqviet Rooms.pdf"))
        lock(comic, "title")
        assert unsure_fields(comic) == {"creators"}
        book_authors.set_by_owner(db, comic, ["Zqbor Qowner"])  # the same name, now confirmed
        assert unsure_fields(comic) == set()
        again = _reread(db, comic)
        assert again.id == comic.id and unsure_fields(again) == set() and _names(again) == ("Zqviet Rooms", ["Zqbor Qowner"])


def test_the_ai_may_turn_a_guess_round_or_confirm_it(folder):
    with session_scope() as db:
        comic = import_file(db, _scan(folder / f"{GUESS}.pdf"))
        ai_fill.apply_book(comic, {"title": "Zqbor Qadam", "writer": ["Zqviet Rooms"], "confidence": 0.9}, "p1")
        assert _names(comic) == ("Zqbor Qadam", ["Zqviet Rooms"]) and unsure_fields(comic) == set()
        save_sidecar(db, comic)  # as the AI's job does
        # what a source wrote stays when the file is read again
        assert _names(_reread(db, comic)) == ("Zqbor Qadam", ["Zqviet Rooms"])

        same = import_file(db, _scan(folder / "Zqbor Qadam - Zqviet Halls.pdf"))
        ai_fill.apply_book(same, {"title": "Zqviet Halls", "writer": ["Zqbor Qadam"], "confidence": 0.9}, "p1")
        assert _names(same) == ("Zqviet Halls", ["Zqbor Qadam"]) and unsure_fields(same) == set()

        locked = import_file(db, _scan(folder / "Zqbor Qadam - Zqviet Doors.pdf"))
        lock(locked, "title", "creators")
        ai_fill.apply_book(locked, {"title": "Zqbor Qadam", "writer": ["Zqviet Doors"], "confidence": 0.9}, "p1")
        assert _names(locked) == ("Zqviet Doors", ["Zqbor Qadam"])

        sure = import_file(db, _scan(folder / "Adam Zornicki - Zqviet Windows.pdf"))
        ai_fill.apply_book(sure, {"title": "Adam Zornicki", "writer": ["Zqviet Windows"], "confidence": 0.9}, "p1")
        assert _names(sure) == ("Zqviet Windows", ["Adam Zornicki"])  # no guess: the AI only fills what is empty


def test_the_other_formats_follow_a_better_name_and_a_guess_stays_one(folder):
    with session_scope() as db:
        book = import_file(db, _scan(folder / f"{GUESS}.pdf"))
        other = import_file(db, _scan(folder / "more" / f"{GUESS}.pdf"))
        other.book_id, other.file_role = book.id, "format"
        db.flush()
        ai_fill.apply_book(book, {"title": "Zqbor Qadam", "writer": ["Zqviet Rooms"], "confidence": 0.9}, "p1")
        ai_fill.share_with_formats(db, book)
        assert _names(other) == ("Zqbor Qadam", ["Zqviet Rooms"]) and unsure_fields(other) == set()
        # the book's own guess, given to a format that has no names, is a guess there too
        other.creators_json, other.title = "{}", None
        mark_unsure(book, {"creators"})
        ai_fill.share_with_formats(db, book)
        assert _names(other)[1] == ["Zqviet Rooms"] and unsure_fields(other) == {"creators"}


def test_a_catalogue_may_replace_guessed_authors(folder):
    with session_scope() as db:
        comic = import_file(db, _scan(folder / f"{GUESS}.pdf"))
        assert "authors" in isbn_lookup.wanted(db, comic)
        assert book_authors.set_book_authors(db, comic, ["Someone Zqelse"], "isbn")
        assert book_authors.book_names(comic) == ["Someone Zqelse"] and unsure_fields(comic) == {"title"}
        assert "authors" not in isbn_lookup.wanted(db, comic)
        assert not book_authors.set_book_authors(db, comic, ["Another Zqone"], "isbn")  # known now


def test_a_catalogue_names_a_guessed_title(folder):
    with session_scope() as db:
        comic = import_file(db, _scan(folder / f"{GUESS}.pdf"))
        answer = {"isbn": "9788300000012", "records": {"openlibrary": {"title": "Zqbor Qadam", "authors": ["Mara Zqviet"]}},
                  "outcomes": {"openlibrary": "found"}, "wanted": ["authors"], "paused": [], "cover": None}
        isbn_lookup.apply(db, comic, answer)
        assert _names(comic) == ("Zqbor Qadam", ["Mara Zqviet"]) and unsure_fields(comic) == set()


def test_a_guess_never_replaces_authors_the_library_has(folder):
    with session_scope() as db:
        comic = import_file(db, _scan(folder / "zqscan.pdf"))
        comic.creators_json = json.dumps({"author": ["Mara Zqviet"]})
        comic.title = "Zqtitle of the AI"
        path = Path(comic.path)
        renamed = path.rename(path.with_name(f"{GUESS}.pdf"))
        comic.path, comic.file_name = str(renamed), renamed.name
        db.flush()
        again = _reread(db, comic)
        assert again.id == comic.id and book_authors.book_names(again) == ["Mara Zqviet"]
        assert again.title == "Zqtitle of the AI" and "creators" not in unsure_fields(again)


def test_a_stored_placeholder_goes_when_the_file_is_read_again(folder):
    with session_scope() as db:
        comic = import_file(db, _scan(folder / "zqscan two.pdf"))
        comic.creators_json = json.dumps({"author": ["Unknown author"]})
        db.flush()
        assert book_authors.book_names(_reread(db, comic)) == []
        comic.creators_json = json.dumps({"author": ["Unknown author"]})
        lock(comic, "creators")
        db.flush()
        assert book_authors.book_names(_reread(db, comic)) == ["Unknown author"]  # the user's field


def test_a_guess_is_no_evidence_for_other_books(folder):
    with session_scope() as db:
        import_file(db, _scan(folder / f"{GUESS}.pdf"))
        db.flush()
        book_authors.sync_all(db)
        second = import_file(db, _scan(folder / "Zqviet Halls - Zqbor Qadam.pdf"))
        assert _names(second) == ("Zqbor Qadam", ["Zqviet Halls"])  # the shape again, not the first book's guess
        assert unsure_fields(second)
        lock(db.scalar(select(Comic).where(Comic.file_name == f"{GUESS}.pdf")), "creators")  # the user says so
        db.flush()
        third = import_file(db, _scan(folder / "Zqviet Doors - Zqbor Qadam.pdf"))
        assert _names(third) == ("Zqviet Doors", ["Zqbor Qadam"]) and not unsure_fields(third)


def test_the_mark_travels_in_the_sidecar(folder):
    with session_scope() as db:
        settings_store.set_setting(db, "write_sidecars", True)
        comic = import_file(db, _scan(folder / f"{GUESS}.pdf"))
        sidecar.write(comic, "book")
        path = Path(comic.path)
        assert sidecar.read(sidecar.sidecar_path(path))["unsure_fields"] == ["creators", "title"]
        library = comic.library
        db.delete(comic)
        db.flush()
        back = scanner.process_file(db, library, path, path.stat())
        assert unsure_fields(back) == {"creators", "title"}
        lock(back, "title")
        assert "unsure_fields" in sidecar.build(back, "book")
        mark_unsure(back, set())
        assert "unsure_fields" not in sidecar.build(back, "book")


def test_an_old_database_gets_the_column(tmp_path):
    from app import migrations

    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE comics DROP COLUMN unsure_fields_json"))
    for _ in range(2):  # idempotent
        migrations.run(engine)
        assert "unsure_fields_json" in {c["name"] for c in inspect(engine).get_columns("comics")}
    engine.dispose()


# --- metadata.opf beside a book -------------------------------------------------------------------------------------------

def _opf(folder: Path, title: str, extra: str = "", head: str = "") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "metadata.opf").write_text(f"""<?xml version='1.0' encoding='utf-8'?>{head}
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uuid_id" version="2.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:title>{title}</dc:title>
    <dc:creator opf:file-as="Qadam, Zqbor" opf:role="aut">Zqbor Qadam</dc:creator>
    <dc:publisher>Zqpress</dc:publisher><dc:language>en</dc:language>
    <dc:identifier opf:scheme="ISBN">9788300000012</dc:identifier>{extra}
  </metadata>
</package>""", encoding="utf-8")


CYCLE = '<meta name="calibre:series" content="Zqharbour Saga"/><meta name="calibre:series_index" content="2.0"/>'


def test_the_record_beside_a_book_names_it(folder):
    _opf(folder / "Zqbor Qadam" / "Zqviet Rooms (12)", "Zqviet Rooms", CYCLE)
    with session_scope() as db:
        comic = import_file(db, _scan(folder / "Zqbor Qadam" / "Zqviet Rooms (12)" / "Zqviet Rooms - Zqbor Qadam.pdf"))
        assert _names(comic) == ("Zqviet Rooms", ["Zqbor Qadam"]) and unsure_fields(comic) == set()
        assert (comic.series_name, comic.number, comic.isbn) == ("Zqharbour Saga", "2", "9788300000012")
        assert comic.publisher_name == "Zqpress" and comic.meta_source == "opf"


def test_the_users_sidecar_goes_before_the_record(folder):
    _opf(folder / "own", "Zqviet Rooms", CYCLE)
    with session_scope() as db:
        path = _scan(folder / "own" / "Zqviet Rooms - Zqbor Qadam.pdf")
        comic = import_file(db, path)
        comic.title = "Zqmy own title"
        lock(comic, "title")
        assert _reread(db, comic).title == "Zqmy own title"


def test_the_record_of_another_book_is_not_taken(folder):
    _opf(folder / "many", "Zqother Book", CYCLE)
    info = books.BookInfo(title="Zqviet Rooms", authors=["Mara Zq"], source="epub")
    assert book_opf.with_record(info, folder / "many" / "Zqviet Rooms.epub") is info
    assert info.series is None and info.source == "epub"
    # the same title inside the file, or in a file name the manager cut short
    info = books.BookInfo(title="Zqother book", source="epub")
    assert book_opf.with_record(info, folder / "many" / "1.epub").series == "Zqharbour Saga"
    long = "Zqviet Rooms of the Zqharbour and the Tides around it"
    _opf(folder / "cut", long)
    assert book_opf.with_record(books.BookInfo(source="pdf"), folder / "cut" / f"{long[:34]} - Zq.pdf").title == long


VOLUME_ONE = CYCLE.replace("Zqharbour Saga", "Zqharbour").replace("2.0", "1.0") \
    + "<dc:description>Volume one.</dc:description>"


@pytest.mark.parametrize("inside", [True, False])
def test_the_record_of_volume_one_is_not_the_other_volumes(folder, inside):
    """Volume 1 is called like the cycle, so every file name of the cycle's folder has its title."""
    cycle = folder / "Zqbor Qadam" / "Zqharbour"
    _opf(cycle, "Zqharbour", VOLUME_ONE)
    titles = {"Zqharbour 01 - Zqharbour": "Zqharbour", "Zqharbour 02 - Zqstorm": "Zqstorm",
              "Zqharbour Zqwinter - Zqbor Qadam": "Zqharbour Zqwinter"}
    with session_scope() as db:
        read = {}
        for stem, title in titles.items():
            path = bookfiles.make_epub(cycle / f"{stem}.epub", title, ["Zqbor Qadam"], description=f"About {title}") \
                if inside else _scan(cycle / f"{stem}.pdf")
            read[title] = import_file(db, path)
        assert [c.meta_source == "opf" for c in read.values()] == [True, False, False]
        one, two, three = (_reread(db, comic) for comic in read.values())
        assert (one.title, one.number, one.isbn, one.summary) == ("Zqharbour", "1", "9788300000012", "Volume one.")
        assert (two.title, two.number, two.isbn) == ("Zqstorm", "2", None)
        assert (three.title, three.number, three.isbn) == ("Zqharbour Zqwinter", None, None)
        assert [c.summary for c in (two, three)] == ([f"About {c.title}" for c in (two, three)] if inside else [None, None])


Q = ["Zqbor Qadam"]
ONE = books.BookInfo(title="Zqharbour", authors=Q, series="Zqharbour", series_index="1.0")
LOOSE = books.BookInfo(title="Zqharbour", authors=Q)  # the library manager was not told the cycle
ROOMS = books.BookInfo(title="Zqviet Rooms", authors=Q, series="Zqharbour Saga", series_index="2.0")


@pytest.mark.parametrize("record,lies_in,stem,title,same", [
    # a file without a title of its own
    (ONE, "Zqharbour", "Zqharbour 1 - Zqbor Qadam", None, True),
    (LOOSE, "Zqharbour", "Zqharbour 01 - Zqbor Qadam", None, True),
    (ONE, "Zqharbour", "Zqharbour 2 - Zqbor Qadam", None, False),
    (LOOSE, "Zqharbour", "Zqharbour 2 - Zqbor Qadam", None, False),
    (ONE, "Zqharbour (1)", "Zqharbour - Zqbor Qadam", None, True), (LOOSE, "Zqharbour", "Zqharbour", None, True),
    (ONE, "Zqbor Qadam", "02 - Zqstorm", None, False), (LOOSE, "Zqharbour", "Zqharbour Zqstorm - Zqbor Qadam", None, False),
    (ONE, "Zqbor Qadam", "Zqbor Qadam - Zqharbour 2 - Zqstorm", None, False),
    # with one: it says which book this is, whatever the file is called
    (ONE, "Zqharbour", "1", "Zqharbour", True), (ONE, "Zqharbour", "scan of Zqharbour", "Zqstorm", False),
    (ROOMS, "many", "Zqviet Rooms and more", "Zqviet Rooms and more", False),
    # a book for itself, its file named by the library manager, by a shop or by hand; a title nobody gave it
    (ROOMS, "Zqviet Rooms (12)", "Zqviet Rooms - Zqbor Qadam", "zqrooms final 2", True),
    (ROOMS, "Zqviet Rooms (12)", "Zqviet Rooms - Zqbor Qadam", "Zqviet Rooms: A Novel", True),
    (ROOMS, "Zqviet Rooms", "Zqbor Qadam - [Zqharbour Saga 02] - Zqviet Rooms (v5.0)", None, True),
    (ROOMS, "many", "Zqviet Rooms (2010) corrected copy", None, True),
    (ROOMS, "many", "Zqharbour Saga 03 - Zqviet Rooms", None, False),
])
def test_whose_record_it_is(record, lies_in, stem, title, same):
    assert book_opf._same_book(record, books.BookInfo(title=title), Path("/books") / lies_in, stem) is same


def test_volumes_named_and_titled_alike_are_told_apart_by_their_number():
    for number, same in (("1", True), ("2", False)):
        info = books.BookInfo(title="Zqharbour", series="Zqharbour", series_index=number)
        assert book_opf._same_book(ONE, info, Path("/books/Zqharbour"), "Zqharbour - Zqbor Qadam") is same
    # the number of a book with a title of its own may have been corrected in the library manager
    info = books.BookInfo(title="Zqviet Rooms", series="Zqharbour Saga", series_index="3")
    assert book_opf._same_book(ROOMS, info, Path("/books/x"), "Zqviet Rooms - Zqbor Qadam")


@pytest.mark.parametrize("content", [
    b"", b"<package", b"<package/>", b"\x00" * 100,
    b'<!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><package xmlns="http://www.idpf.org/2007/opf"><metadata/></package>',
    b'<package xmlns="http://www.idpf.org/2007/opf"><metadata>' + b" " * (book_opf.MAX_BYTES + 1) + b"</metadata></package>",
])
def test_a_broken_or_hostile_record_changes_nothing(tmp_path, content):
    (tmp_path / "metadata.opf").write_bytes(content)
    info = books.BookInfo(title="Zqviet Rooms", source="epub")
    assert book_opf.with_record(info, tmp_path / "Zqviet Rooms.epub") is info


def test_only_a_book_file_makes_the_app_read_the_record(folder, monkeypatch):
    _opf(folder / "once", "Zqviet Rooms")
    read = []
    monkeypatch.setattr(book_opf, "_read", lambda path: read.append(path))
    with session_scope() as db:
        path = _scan(folder / "once" / "Zqviet Rooms.pdf")
        comic = import_file(db, path)
        assert len(read) == 1
        scanner.process_file(db, comic.library, path, path.stat())  # unchanged: nothing is read
        assert len(read) == 1


# --- packages of old e-books ----------------------------------------------------------------------------------------------

def _package(path: Path, metadata: str) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                    '<rootfile full-path="c.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        zf.writestr("c.opf", f'<package xmlns="http://www.idpf.org/2007/opf"><metadata>{metadata}</metadata><manifest>'
                    '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>'
                    '<spine><itemref idref="c1"/></spine></package>')
        zf.writestr("c1.xhtml", "<html xmlns='http://www.w3.org/1999/xhtml'><body><p>Text.</p></body></html>")
    return path


def test_fields_inside_a_wrapper_are_read(tmp_path):
    info = books.read_epub(_package(tmp_path / "a.epub", """
        <dc-metadata xmlns:dc="http://purl.org/dc/elements/1.0/"><dc:Title>Zqviet Rooms</dc:Title>
        <dc:Creator role="aut">Zqbor Qadam</dc:Creator><dc:Language>pl</dc:Language></dc-metadata>
        <x-metadata><meta name="calibre:series" content="Zqharbour Saga"/></x-metadata>"""))
    assert (info.title, info.authors, info.language, info.series) == ("Zqviet Rooms", ["Zqbor Qadam"], "pl", "Zqharbour Saga")


@pytest.mark.parametrize("name,filed,read", [
    ("Qadam Zqbor", "Qadam, Zqbor", "Zqbor Qadam"),  # the package says which word is the family name
    ("Zqbor Qadam", "Qadam, Zqbor", "Zqbor Qadam"),
    ("Qadam Zqbor", "Qadam Zqbor", "Qadam Zqbor"),  # it says nothing
    ("Qadam Zqbor", "Other, Zqbor", "Qadam Zqbor"),  # somebody else
    ("Adam Zqbor", "Adam, Zqbor", "Zqbor Adam"),  # against the list of given names: the package knows better
])
def test_file_as_says_which_word_is_the_family_name(tmp_path, name, filed, read):
    info = books.read_epub(_package(tmp_path / "b.epub", f"""
        <dc:title xmlns:dc="http://purl.org/dc/elements/1.1/">Zqviet Rooms</dc:title>
        <dc:creator xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf"
         opf:file-as="{filed}">{name}</dc:creator>"""))
    assert books.people(info.authors) == [read]


def test_a_real_epub_is_read_as_before(tmp_path):
    path = bookfiles.make_epub(tmp_path / "x.epub", "Zqviet Rooms", ["Zqbor Qadam", "Mara Zq"], series="Zqharbour Saga", index="2")
    info = books.read_book(path)
    assert (info.title, info.authors, info.series, info.series_index) == ("Zqviet Rooms", ["Zqbor Qadam", "Mara Zq"],
                                                                         "Zqharbour Saga", "2")
