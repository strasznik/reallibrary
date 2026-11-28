"""Books always live in the Books library; Books and Artbooks hold only the format
"book"; story arcs (.cbz/.cbr named "story arc" + a .txt list); no ComicVine for books; statistics per kind."""

import json
import logging
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from app import jobs
from app.api import comics as comics_api
from app.api.common import FORMAT_ORDER
from app.db import session_scope
from app.models import Comic, Library, OrganizeItem, ReadProgress, User, formats_for_kind
from app.services import organizer, story_arc, trash
from app.services.formats import is_story_arc_name
from app.services.library import comicvine_applies, lock
from tests.test_file_safety_0_26 import H, _admin, _books_lib, _pdf
from tests.test_trash_and_dump import import_file, libs, make_cbz  # noqa: F401 (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import bookfiles  # noqa: E402


@pytest.fixture(autouse=True, scope="module")
def _authors_are_real():
    """E-books read here carry authors from their files; other modules' one-time passes count comics with an
    author outside manga in the shared database, so they are marked as edited by hand afterwards."""
    yield
    with session_scope() as db:
        for comic in db.scalars(select(Comic).where(Comic.file_name.like("%Ztest%"))):
            lock(comic, "creators")


def _lib(db, libs, kind: str, name: str) -> Library:  # noqa: F811
    lib = db.scalar(select(Library).where(Library.kind == kind, Library.is_dump.is_(False)))
    if lib is None:
        lib = Library(name=name, path=str(libs / name), kind=kind, sort_order=5)
        db.add(lib)
        db.flush()
    Path(lib.path).mkdir(parents=True, exist_ok=True)
    return lib


def _comics(db) -> Library:
    return db.scalar(select(Library).where(Library.name == "Comics"))


def _epub(path: Path, title: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return bookfiles.make_epub(path, title, ["A. Ztest"])


# --- story arcs --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name,expected", [
    ("Batman Court of Owls Story Arc.cbz", True), ("x-story-arc.CBR", True), ("Ztest StoryArc.cbz", True),
    ("Ztest_story_arc_01.cbr", True), ("Ztest Story Arcs.cbz", True),
    ("Ztest Story Arc.pdf", False), ("Ztest Story Arc.cb7", False), ("Ztest Story Arc.epub", False),
    ("Ztest History Archive.cbz", False), ("Ztest Storyline.cbz", False), ("Ztest Omnibus.cbz", False),
])
def test_only_the_name_and_type_make_a_story_arc(name, expected):
    assert is_story_arc_name(name) is expected


def test_story_arc_list_parsing_keeps_every_line():
    text = "﻿Batman (2011) #1-7\n\n- Batman Annual #1\nNightwing #8, #9\nprologue chapter\n"
    entries = story_arc.parse_list(text)
    labels = [e["label"] for e in entries]
    assert labels[0].startswith("Batman") and "1" in labels[0] and "7" in labels[0]
    assert any(e.get("series") == "Batman Annual" or "Annual" in e["label"] for e in entries)
    assert sum(1 for e in entries if "Nightwing" in e["label"]) >= 1
    assert entries[-1] == {"label": "prologue chapter"}  # a line it cannot read stays as a label


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp1250"])
def test_story_arc_list_encodings(encoding):
    data = "Wiedźmin: Żółć #1-3\nŚwięta księga\n".encode(encoding)
    text = story_arc.decode(data)
    assert "Wiedźmin" in text and "Święta" in text


def _story_arc(libs, folder: str, name: str, lines: str, *, encoding="utf-8") -> Path:  # noqa: F811
    path = make_cbz(libs / folder / f"{name}.cbz", pages=4)
    path.with_suffix(".txt").write_bytes(lines.encode(encoding))
    return path


def test_scan_reads_a_story_arc_and_its_list(libs):  # noqa: F811
    path = _story_arc(libs, "Comics/DC/Ztest Owls", "Ztest Owls Story Arc", "Ztest Owls #1-7\nZtest Owls Annual #1\n")
    with session_scope() as db:
        comic = import_file(db, path)
        assert comic.format == "story_arc"
        assert comic.collected_source == "txt" and comic.collected_status == "manual"
        labels = [e["label"] for e in json.loads(comic.collected_json)]
        assert len(labels) == 2 and "Annual" in labels[1]
        # the .txt is no item of its own
        assert db.scalar(select(Comic.id).where(Comic.path == str(path.with_suffix(".txt")))) is None
        db.commit()
    plain = make_cbz(libs / "Comics" / "DC" / "Ztest Owls" / "Ztest Owls 001.cbz", pages=3)
    with session_scope() as db:
        assert import_file(db, plain).format != "story_arc"


def test_a_changed_list_is_read_again_by_a_scan(libs):  # noqa: F811
    from app.services.scanner import scan_library

    path = _story_arc(libs, "Comics/DC/Ztest Relist", "Ztest Relist Story Arc", "Ztest Relist #1\n")
    with session_scope() as db:
        comic_id = import_file(db, path).id
        db.commit()
    txt = path.with_suffix(".txt")
    txt.write_text("Ztest Relist #1-4\nZtest Relist Special #1\n", encoding="cp1250")
    import os
    import time

    st = txt.stat()
    os.utime(txt, (st.st_atime, time.time() + 5))
    with session_scope() as db:
        scan_library(db, _comics(db))
    with session_scope() as db:
        assert len(json.loads(db.get(Comic, comic_id).collected_json)) == 2


def test_ocr_and_comicvine_never_overwrite_the_txt_list(libs, monkeypatch):  # noqa: F811
    path = _story_arc(libs, "Comics/DC/Ztest Ocr", "Ztest Ocr Story Arc", "Ztest Ocr #1-3\n")
    with session_scope() as db:
        comic = import_file(db, path)
        comic.collected_status = "pending"  # as if something asked again
        db.commit()
        comic_id = comic.id
    called = []
    monkeypatch.setattr("app.services.collected.find_in_file", lambda *a, **k: called.append(1) or ([], None, None))

    class Ctx:
        def update(self, **kw):
            pass

        def fail_item(self, *a):
            pass

    jobs.HANDLERS["collected"](Ctx(), {"comic_ids": [comic_id]})
    assert not called
    with session_scope() as db:
        comic = db.get(Comic, comic_id)
        assert comic.collected_source == "txt" and "Ztest Ocr" in comic.collected_json


def test_story_arc_list_travels_with_accept_trash_restore_and_move(libs):  # noqa: F811
    taken = make_cbz(libs / "Comics" / "Ztest Pub" / "Ztest Travel" / "Ztest Travel Story Arc.cbz", pages=2)
    src = _story_arc(libs, "Dump", "Ztest Travel Story Arc", "Ztest Travel #1-2\n")
    with session_scope() as db:
        import_file(db, taken)
        comic = import_file(db, src)
        item = organizer.propose(db, comic)
        item.publisher, item.series = "Ztest Pub", "Ztest Travel"
        organizer.refresh_destination(db, item)
        organizer.apply_item(db, item, allow_duplicate=True)
        db.commit()
        dest = Path(comic.path)
        assert dest.name == "Ztest Travel Story Arc (2).cbz"  # the name was taken: " (2)"
        assert dest.with_suffix(".txt").is_file() and not src.with_suffix(".txt").exists()
        assert taken.with_suffix(".txt").exists() is False  # the other file got no list
        assert comic.format == "story_arc" and "Ztest Travel" in comic.collected_json
        tr = trash.move_to_trash(db, comic)
        db.commit()
        in_trash = Path(tr.trash_path)
        assert in_trash.with_suffix(".txt").is_file() and not dest.with_suffix(".txt").exists()
        trash.restore_item(db, tr)
        db.commit()
        assert dest.with_suffix(".txt").is_file()
        manga = _lib(db, libs, "manga", "Manga")
        organizer.move_to_library(db, comic, manga)
        db.commit()
        moved = Path(comic.path)
        assert moved.with_suffix(".txt").is_file() and not dest.with_suffix(".txt").exists()
        assert comic.format != "story_arc"  # Manga has no story arcs


def test_a_replace_from_the_dump_trashes_the_old_list_and_brings_the_new(libs):  # noqa: F811
    from app.services.replace import replace_from_dump

    old = _story_arc(libs, "Comics/Ztest Rep", "Ztest Rep Story Arc", "Ztest Rep #1\n")
    new = _story_arc(libs, "Dump", "Ztest Rep Story Arc", "Ztest Rep #1-5\n")
    with session_scope() as db:
        target = import_file(db, old)
        dump = import_file(db, new)
        db.commit()
        comic = replace_from_dump(db, dump, target)
        db.commit()
        assert Path(comic.path).with_suffix(".txt").read_text() == "Ztest Rep #1-5\n"
        assert not new.with_suffix(".txt").exists()
        assert "5" in comic.collected_json
        trashed = [p for p in Path(db.scalar(select(Library).limit(1)).path).parents[0].rglob("Ztest Rep Story Arc*.txt")
                   if "_Trash" in str(p) or "Trash" in str(p)]
        assert trashed and trashed[0].read_text() == "Ztest Rep #1\n"


def test_story_arc_ranks_above_omnibus_and_is_comics_only():
    assert FORMAT_ORDER["story_arc"] > FORMAT_ORDER["omnibus"]
    assert "story_arc" in formats_for_kind("comic")
    assert "story_arc" not in formats_for_kind("manga")


def test_ai_never_proposes_or_overrides_a_story_arc(libs):  # noqa: F811
    with session_scope() as db:
        comic = import_file(db, make_cbz(libs / "Comics" / "Ztest Ai" / "Ztest Ai 001.cbz"))
        assert comics_api._suggested_format(comic, "story_arc") is None
        assert comics_api._suggested_format(comic, "tpb") == "tpb"
        comic.format = "story_arc"
        assert comics_api._suggested_format(comic, "omnibus") is None
        db.rollback()


# --- formats per library kind ------------------------------------------------------------------------------------

def test_books_and_artbooks_offer_only_book():
    assert formats_for_kind("book") == ("book",)
    assert formats_for_kind("artbook") == ("book",)
    assert "book" not in formats_for_kind("comic") and "book" not in formats_for_kind("manga")
    assert "artbook" not in formats_for_kind("comic")


def test_the_api_refuses_a_comic_format_in_books_and_artbooks(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        art = _lib(db, libs, "artbook", "Artbooks")
        book = import_file(db, _epub(libs / "Books" / "Ztest Author" / "Ztest Fmt.epub", "Ztest Fmt"))
        artbook = import_file(db, _pdf(libs / "Artbooks" / "Ztest Art" / "The Art of Ztest.pdf"))
        db.commit()
        ids = book.id, artbook.id
        assert books.kind == "book" and art.kind == "artbook"
        assert artbook.format == "book" and artbook.library_id == art.id
    client = _admin()
    try:
        for cid in ids:
            res = client.patch(f"/api/comics/{cid}", json={"format": "tpb"}, headers=H)
            assert res.status_code == 400 and "only the format Book" in res.text
        res = client.post("/api/comics/bulk", json={"comic_ids": list(ids), "format": "omnibus"}, headers=H)
        assert res.status_code == 400
        res = client.patch(f"/api/comics/{ids[1]}", json={"title": "The Art of Ztest"}, headers=H)
        assert res.status_code == 200 and res.json()["format"] == "book"
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:  # an artbook stays in Artbooks: format "book" alone is no book's evidence
        artbook = db.get(Comic, ids[1])
        assert artbook.library.kind == "artbook" and not organizer.evident_book(db, artbook)
        assert artbook not in organizer.books_outside_books(db)


def test_artbooks_get_the_book_format_once_at_startup(libs):  # noqa: F811
    from app.main import artbooks_book_format

    with session_scope() as db:
        _lib(db, libs, "artbook", "Artbooks")
        comic = import_file(db, make_cbz(libs / "Artbooks" / "Ztest Old" / "Ztest Old Artbook.cbz"))
        comic.format = "tpb"
        db.commit()
        cid = comic.id
    with session_scope() as db:
        assert artbooks_book_format(db) >= 1
    with session_scope() as db:
        comic = db.get(Comic, cid)
        assert comic.format == "book" and comic.library.kind == "artbook"
        side = json.loads(Path(comic.path + ".comicvine.json").read_text())
        assert side.get("format") == "book"
        assert artbooks_book_format(db) == 0  # idempotent


# --- books live in the Books library -----------------------------------------------------------------------------

def test_a_dump_book_follows_no_comic_series_lead_to_comics(libs):  # noqa: F811
    """An EPUB + PDF of one book; the user set the PDF's format to book and its series; the
    EPUB followed the PDF's library (Comics). Both go to Books now."""
    with session_scope() as db:
        books = _books_lib(db, libs)
        epub = import_file(db, _epub(libs / "Dump" / "Ztest Pair.epub", "Ztest Pair"))
        pdf = import_file(db, _pdf(libs / "Dump" / "Ztest Pair.pdf"))
        p_item = organizer.propose(db, pdf)
        e_item = organizer.propose(db, epub)
        assert e_item.library_id == books.id
        assert p_item.library_id == books.id  # the PDF next to an EPUB of the same name is that book
        organizer.update_item(db, p_item, {"format": "book", "series": "Ztest Pair"})
        organizer.propose(db, epub)
        assert p_item.library_id == books.id and e_item.library_id == books.id
        # a stale proposal (made by 0.27) aiming at Comics, not chosen by the user: the accept files it in Books
        p_item.library_id = _comics(db).id
        organizer.apply_item(db, p_item)
        assert pdf.library_id == books.id and pdf.format == "book"
        db.commit()


def test_a_book_goes_elsewhere_only_when_the_user_confirms(libs):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        comic = import_file(db, _epub(libs / "Dump" / "Ztest Confirm.epub", "Ztest Confirm"))
        item = organizer.propose(db, comic)
        comics_id = _comics(db).id
        db.commit()
        item_id = item.id
    client = _admin()
    try:
        res = client.patch(f"/api/dump/items/{item_id}?alone=true", json={"library_id": comics_id}, headers=H)
        assert res.status_code == 428 and "Books library" in res.text
        res = client.patch(f"/api/dump/items/{item_id}?alone=true", json={"format": "tpb"}, headers=H)
        assert res.status_code == 400  # a comic format for a file going to Books
        res = client.patch(f"/api/dump/items/{item_id}?alone=true",
                           json={"library_id": comics_id, "keep_library": True}, headers=H)
        assert res.status_code in (200, 202), res.text
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:
        item = db.get(OrganizeItem, item_id)
        assert item.library_id == comics_id and "keep_library" in json.loads(item.edited_json)
        assert not organizer.book_unconfirmed(db, item)
        # an older unconfirmed choice: the accept refuses with a clear reason
        item.edited_json = json.dumps(["library_id"])
        with pytest.raises(ValueError, match="is a book"):
            organizer.apply_item(db, item)
        db.rollback()


def test_the_editor_files_a_book_format_in_books_with_its_other_files(libs, caplog):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        folder = libs / "Comics" / "Ztest Pub" / "Ztest Editor"
        pdf = import_file(db, _pdf(folder / "Ztest Editor.pdf"))
        epub_path = _epub(folder / "Ztest Editor.epub", "Ztest Editor")
        # an EPUB in Comics with a comic format: what 0.27 left after a book was filed there
        epub = import_file(db, epub_path)
        epub.format = "issue"
        db.commit()
        pdf_id, epub_id, books_id = pdf.id, epub.id, books.id
    client = _admin()
    caplog.set_level(logging.INFO, logger="app.audit")
    try:
        res = client.patch(f"/api/comics/{pdf_id}", json={"format": "book"}, headers=H)
        assert res.status_code == 200, res.text
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:
        pdf, epub = db.get(Comic, pdf_id), db.get(Comic, epub_id)
        assert pdf.library_id == books_id and epub.library_id == books_id
        assert Path(pdf.path).is_file() and Path(epub.path).is_file()
        assert {pdf.format, epub.format} == {"book"}
        assert (pdf.book_id == epub.id) or (epub.book_id == pdf.id)  # linked as one book in Books
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("FILE move to library")]
    assert len(lines) == 2


def test_diagnostics_lists_and_moves_books_outside_books(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        folder = libs / "Comics" / "Ztest Lanterns" / "Ztest Harbour"
        epub = import_file(db, _epub(folder / "Ztest Harbour.epub", "Ztest Harbour"))
        pdf = import_file(db, _pdf(folder / "Ztest Harbour.pdf"))
        epub.format = pdf.format = "book"  # a book format outside Books
        db.commit()
        ids = epub.id, pdf.id
    client = _admin()
    try:
        listed = client.get("/api/admin/books-outside-books", headers=H).json()
        mine = [i for i in listed["items"] if "Ztest Harbour" in i["path"]]
        assert len(mine) == 1 and set(mine[0]["files"]) == {"Ztest Harbour.epub", "Ztest Harbour.pdf"}
        res = client.post("/api/admin/books-outside-books/move", json={"comic_ids": [mine[0]["id"]]}, headers=H)
        assert res.status_code == 200 and res.json() == {"moved": 2, "errors": []}
        listed = client.get("/api/admin/books-outside-books", headers=H).json()
        assert not [i for i in listed["items"] if "Ztest Harbour" in i["path"]]
    finally:
        client.__exit__(None, None, None)
    with session_scope() as db:
        assert {db.get(Comic, i).library_id for i in ids} == {books.id}


# --- no ComicVine for books --------------------------------------------------------------------------------------

def test_books_never_go_to_comicvine(libs, monkeypatch):  # noqa: F811
    with session_scope() as db:
        _books_lib(db, libs)
        book = import_file(db, _epub(libs / "Books" / "Ztest Cv" / "Ztest Cv.epub", "Ztest Cv"))
        book.meta_status = "pending"  # as if an older build left it waiting
        dump_book = import_file(db, _epub(libs / "Dump" / "Ztest Cvdump.epub", "Ztest Cvdump"))
        db.commit()
        ids = book.id, dump_book.id
        assert not comicvine_applies(book) and not comicvine_applies(dump_book)
    asked = []
    monkeypatch.setattr("app.services.comicvine.auto_match", lambda *a, **k: asked.append(1))

    class Ctx:
        def update(self, **kw):
            pass

        def fail_item(self, *a):
            pass

    from app import settings_store

    with session_scope() as db:
        settings_store.set_setting(db, "comicvine_api_key", "ztest-key")  # no request is made: auto_match is fake
    try:
        jobs.HANDLERS["metadata"](Ctx(), {"comic_ids": list(ids)})
    finally:
        with session_scope() as db:
            settings_store.set_setting(db, "comicvine_api_key", "")
    assert not asked
    with session_scope() as db:
        assert db.get(Comic, ids[0]).meta_status == "skipped"  # not waiting for ComicVine for ever
    client = _admin()
    try:
        res = client.post(f"/api/comics/{ids[0]}/match", json={"volume_id": 1}, headers=H)
        assert res.status_code == 400 and "ComicVine does not catalogue books" in res.text
        res = client.post(f"/api/comics/{ids[0]}/describe?source=comicvine", headers=H)
        assert res.status_code == 400
    finally:
        client.__exit__(None, None, None)


# --- statistics per kind -----------------------------------------------------------------------------------------

def test_statistics_count_every_kind(libs):  # noqa: F811
    from app.services.stats import by_kind

    with session_scope() as db:
        user = db.scalar(select(User).where(User.username == "u"))
        before = by_kind(db, user.id)
        _books_lib(db, libs)
        _lib(db, libs, "manga", "Manga")
        _lib(db, libs, "artbook", "Artbooks")
        comic = import_file(db, make_cbz(libs / "Comics" / "Ztest Stat" / "Ztest Stat 001.cbz", pages=5))
        manga = import_file(db, make_cbz(libs / "Manga" / "Ztest Stat" / "Ztest Stat v01.cbz", pages=4))
        art = import_file(db, make_cbz(libs / "Artbooks" / "Ztest Stat" / "Ztest Stat Art.cbz", pages=6))
        book = import_file(db, _epub(libs / "Books" / "Ztest Stat" / "Ztest Stat.epub", "Ztest Stat"))
        db.add(ReadProgress(user_id=user.id, comic_id=comic.id, page=4, completed=True))
        db.add(ReadProgress(user_id=user.id, comic_id=book.id, page=1, completed=False, percentage=0.4))
        db.commit()
        after = by_kind(db, user.id)
    d = {k: {f: after["kinds"][k][f] - before["kinds"][k][f] for f in after["kinds"][k]} for k in after["kinds"]}
    assert d["comic"]["items"] == 1 and d["comic"]["pages"] == 5 and d["comic"]["read"] == 1
    assert d["comic"]["pages_read"] == 5
    assert d["manga"]["items"] == 1 and d["manga"]["pages"] == 4 and d["manga"]["unread"] == 1
    assert d["artbook"]["items"] == 1 and d["artbook"]["pages"] == 6
    assert d["book"]["items"] == 1 and d["book"]["pages"] == 0 and d["book"]["chapters"] == book.page_count
    assert d["book"]["in_progress"] == 1 and d["book"]["pages_read"] == 0  # chapters are not pages
    assert after["total"]["items"] - before["total"]["items"] == 4
    assert all(d[k]["size"] > 0 for k in ("comic", "manga", "artbook", "book"))
    client = _admin()
    try:
        res = client.get("/api/admin/stats/kinds", headers=H)
        assert res.status_code == 200 and set(res.json()["kinds"]) >= {"comic", "manga", "artbook", "book", "dump"}
    finally:
        client.__exit__(None, None, None)


def test_setting_book_on_a_dump_comic_sends_it_to_books(libs):  # noqa: F811
    with session_scope() as db:
        books = _books_lib(db, libs)
        comic = import_file(db, _pdf(libs / "Dump" / "Ztest Textbook.pdf"))
        item = organizer.propose(db, comic)
        assert item.library_id == _comics(db).id  # a lone PDF: a comic until someone says otherwise
        organizer.update_item(db, item, {"library_id": _comics(db).id}, propagate=False)  # even a chosen library
        organizer.check_dump_edit(db, item, {"format": "book"})  # allowed: it means "this is a book"
        organizer.update_item(db, item, {"format": "book"}, propagate=False)
        assert item.library_id == books.id and item.format == "book"
        db.rollback()
