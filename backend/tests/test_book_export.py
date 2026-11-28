""""Download all books" as one streamed ZIP (services/book_export.py, GET /api/books/export.zip).
Paths, one file per book (EPUB, else MOBI/AZW3, else nothing; "Only EPUB" mode), versions, what is left out, the
streamed ZIP itself (names, byte-identical contents, exact Content-Length, ZIP64), and who may download. Made-up
names only."""

import io
import json
import os
import zipfile
from datetime import date

import pytest
from app.db import session_scope
from app.models import BookVersionChoice, Comic, Library, Series, User
from app.services import book_export
from app.services.book_export import Entry, ZipStream, arc_name, safe_part, unique_names
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from tests.test_regressions_0_04 import _signed_in, _user
from tests.test_trash_and_dump import libs  # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _own_libraries(libs):  # noqa: F811
    """The shared test database keeps its default libraries (Dump!) and loses the ones these tests made."""
    yield
    with session_scope() as db:
        ids = list(db.scalars(select(Library.id).where(Library.name.like("ExportBooks %") | Library.name.like("ExportScope %"))))
        comic_ids = list(db.scalars(select(Comic.id).where(Comic.library_id.in_(ids))))
        db.execute(delete(BookVersionChoice).where(BookVersionChoice.book_id.in_(comic_ids)))
        db.execute(update(Comic).where(Comic.id.in_(comic_ids)).values(book_id=None))
        db.execute(delete(Comic).where(Comic.id.in_(comic_ids)))
        db.execute(delete(Series).where(Series.library_id.in_(ids)))
        db.execute(delete(Library).where(Library.id.in_(ids)))


# --- names -----------------------------------------------------------------------------------------------------------

def test_path_with_cycle_and_number():
    assert arc_name(book_type="Fantastyka", author="Anna Zielińska", cycle="Saga Mgieł", number="3",
                    title="Wieża nad rzeką", ext=".epub", lang="pl") == \
        "Fantastyka/Anna Zielińska/Saga Mgieł/03 - Wieża nad rzeką.epub"


def test_path_cycle_without_number_and_book_without_cycle():
    assert arc_name(book_type="IT", author="Jan Testowy", cycle="Poradniki", number=None, title="Sieci", ext=".epub") \
        == "IT/Jan Testowy/Poradniki/Sieci.epub"
    # the stand-in series (the book's own title) is no cycle
    assert arc_name(book_type="IT", author="Jan Testowy", cycle="Sieci", number="", title="Sieci", ext=".mobi") \
        == "IT/Jan Testowy/Sieci.mobi"
    assert arc_name(book_type="IT", author="Jan Testowy", cycle=None, number="2", title="Sieci", ext=".epub") \
        == "IT/Jan Testowy/Sieci.epub"


def test_path_without_type_or_author_by_language():
    assert arc_name(book_type=None, author=None, cycle=None, number=None, title="Coś", ext=".epub", lang="pl") \
        == "Bez kategorii/Nieznany autor/Coś.epub"
    assert arc_name(book_type="", author="", cycle=None, number=None, title="Something", ext=".EPUB", lang="en") \
        == "Uncategorized/Unknown author/Something.epub"
    assert arc_name(book_type=None, author=None, cycle=None, number=None, title="", ext=".epub", lang="pl") \
        == "Bez kategorii/Nieznany autor/Bez tytułu.epub"


def test_unsafe_characters_and_reserved_names():
    assert safe_part('Diuna: Mesjasz / część 1\\2 *?"<>|') == "Diuna - Mesjasz - część 1-2"
    assert safe_part("tab\there\x00\x1f end. . ") == "tab here end"
    assert safe_part("...hidden") == "hidden"
    assert safe_part("CON") == "CON_" and safe_part("nul.txt") == "nul.txt_" and safe_part("Console") == "Console"
    assert safe_part("  ") == "_" and safe_part(None, "x") == "x"
    name = arc_name(book_type="A:B", author="C/D", cycle="E?F", number="1.5", title="G*H.", ext=".epub")
    assert name == "A -B/C-D/EF/01.5 - GH.epub"


def test_polish_letters_kept_and_normalized():
    decomposed = "Żółw"  # Ż and ó as letter + combining mark (macOS spelling)
    assert safe_part(decomposed) == "Żółw"
    assert safe_part("Zażółć gęślą jaźń") == "Zażółć gęślą jaźń"


def test_long_parts_are_capped_in_characters_and_bytes():
    long = "ż" * 300
    name = arc_name(book_type=long, author=long, cycle=long, number="12", title="ó" * 300, ext=".epub")
    parts = name.split("/")
    assert all(len(p) <= book_export.FOLDER_CHARS for p in parts[:3])
    assert len(parts[3]) <= book_export.NAME_CHARS and parts[3].endswith(".epub")
    assert all(len(p.encode()) <= book_export.PART_BYTES for p in parts)
    assert len(name) < 255  # a whole path fits an SD card / Windows


def test_clashes_are_numbered_without_case():
    names = unique_names(["A/B/T.epub", "A/B/t.epub", "a/b/T.epub", "A/C/T.epub", "A/B/T.mobi"])
    assert names == ["A/B/T.epub", "A/B/t (2).epub", "A/B/T (3).epub", "A/C/T.epub", "A/B/T.mobi"]
    # a folder keeps its first spelling
    assert unique_names(["Fantasy/X/a.epub", "fantasy/Y/b.epub"]) == ["Fantasy/X/a.epub", "Fantasy/Y/b.epub"]


def test_zip_name():
    day = date(2026, 11, 18)
    assert book_export.zip_name("pl", day) == "RealLibrary-ksiazki-2026-11-18.zip"
    assert book_export.zip_name("pl", day, only_epub=True) == "RealLibrary-ksiazki-epub-2026-11-18.zip"
    assert book_export.zip_name("en", day) == "RealLibrary-books-2026-11-18.zip"


# --- the library ------------------------------------------------------------------------------------------------------

class Lib:
    def __init__(self, tmp_path):
        self.root = tmp_path
        with session_scope() as db:
            lib = Library(name=f"ExportBooks {tmp_path.name}", path=str(tmp_path / "Books"), kind="book")
            db.add(lib)
            db.flush()
            self.id = lib.id
        self.n = 0

    def file(self, name: str, size: int | None = None) -> tuple[str, bytes]:
        self.n += 1
        data = os.urandom(size if size is not None else 1000 + 137 * self.n)
        path = self.root / "Books" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path), data

    def book(self, name: str, *, title=None, author="Jan Testowy", cycle=None, number=None, book_type=None,
             book_id=None, role=None, missing=False, trashed=False, size=None, **kw) -> tuple[int, bytes]:
        path, data = self.file(name, size)
        ext = os.path.splitext(name)[1].lower()
        with session_scope() as db:
            series_id = None
            if cycle and book_id is None:
                s = db.scalar(select(Series).where(Series.library_id == self.id, Series.name == cycle))
                if s is None:
                    s = Series(library_id=self.id, name=cycle, key=f"export-{self.id}-{cycle.casefold()}")
                    db.add(s)
                    db.flush()
                series_id = s.id
            c = Comic(library_id=self.id, path=path, file_name=name, file_ext=ext, file_size=len(data),
                      file_mtime=os.stat(path).st_mtime, series_name=cycle or (title or ""), series_id=series_id,
                      title=title, number=number, book_type=book_type, book_id=book_id, file_role=role or "",
                      format="attachment" if role == "attachment" else "book", missing=missing, trashed=trashed,
                      creators_json=json.dumps({"author": [author]} if author else {}, ensure_ascii=False), **kw)
            db.add(c)
            db.flush()
            return c.id, data


def _plan(lib, user=None, **kw):
    with session_scope() as db:
        u = db.get(User, user) if user else None
        return book_export.plan(db, u, library_ids=[lib.id], **kw)


def test_epub_else_mobi_else_skip_and_only_epub_mode(tmp_path):
    lib = Lib(tmp_path)
    a, _ = lib.book("a.pdf", title="Alfa", book_type="IT")
    lib.book("a.epub", title="Alfa", book_id=a, role="format")
    lib.book("a.mobi", title="Alfa", book_id=a, role="format")
    lib.book("a-extras.zip", title="Alfa", book_id=a, role="attachment")
    b, _ = lib.book("b.mobi", title="Beta")
    lib.book("b.pdf", title="Beta", book_id=b, role="format")
    c, _ = lib.book("c.azw3", title="Gamma")
    lib.book("d.pdf", title="Delta")  # no EPUB, no Kindle file: left out
    k, _ = lib.book("k.kepub", title="Kappa")

    entries, stats = _plan(lib, lang="pl")
    got = {e.name: os.path.basename(e.path) for e in entries}
    assert got == {"IT/Jan Testowy/Alfa.epub": "a.epub", "Bez kategorii/Jan Testowy/Beta.mobi": "b.mobi",
                   "Bez kategorii/Jan Testowy/Gamma.azw3": "c.azw3", "Bez kategorii/Jan Testowy/Kappa.kepub": "k.kepub"}
    assert stats["books"] == 4 and stats["skipped_no_epub"] == 1 and stats["skipped_missing_file"] == 0
    assert len({e.book_id for e in entries}) == len(entries)  # one file per book

    entries, stats = _plan(lib, lang="pl", only_epub=True)
    assert sorted(os.path.basename(e.path) for e in entries) == ["a.epub", "k.kepub"]
    assert stats["skipped_no_epub"] == 3


def test_one_version_per_book_default_and_users_choice(tmp_path):
    lib = Lib(tmp_path)
    book, _ = lib.book("v.epub", title="Wersje", size=3000)
    small, _ = lib.book("v-small.epub", title="Wersje", book_id=book, role="format", size=1000)
    default_pick, _ = lib.book("v-pick.epub", title="Wersje", book_id=book, role="format", size=2000,
                             version_default=True)
    entries, _ = _plan(lib)
    assert [e.comic_id for e in entries] == [default_pick]  # the book's default version (the one marked as default)

    uid = _user("export-reader", "export-pass-1")
    with session_scope() as db:
        db.add(BookVersionChoice(user_id=uid, book_id=book, family="epub", comic_id=small))
    entries, _ = _plan(lib, uid)
    assert [e.comic_id for e in entries] == [small]  # the reader's own "Read this version"
    entries, _ = _plan(lib)
    assert [e.comic_id for e in entries] == [default_pick]  # others still get the default


def test_trashed_missing_and_gone_files_left_out(tmp_path):
    lib = Lib(tmp_path)
    lib.book("ok.epub", title="Ok")
    lib.book("trashed.epub", title="Trashed", trashed=True)
    lib.book("missing.epub", title="Missing", missing=True)
    gone, _ = lib.book("gone.epub", title="Gone")
    with session_scope() as db:
        os.remove(db.get(Comic, gone).path)
    entries, stats = _plan(lib)
    assert [os.path.basename(e.path) for e in entries] == ["ok.epub"]
    assert stats["skipped_missing_file"] == 1
    entries, stats = _plan(lib, check_files=False)  # the summary: database only
    assert len(entries) == 2 and stats["skipped_missing_file"] == 0


def test_only_enabled_books_libraries(tmp_path):
    with session_scope() as db:
        libs = {name: Library(name=f"ExportScope {name} {tmp_path.name}", path=str(tmp_path / name), kind=kind,
                              enabled=enabled)
                for name, kind, enabled in (("books", "book", True), ("off", "book", False), ("comics", "comic", True))}
        db.add_all(libs.values())
        db.flush()
        ids = book_export._books_libraries(db)
        assert libs["books"].id in ids
        assert libs["off"].id not in ids and libs["comics"].id not in ids
        assert not set(ids) & set(db.scalars(select(Library.id).where(Library.is_dump.is_(True))))


def test_cycle_number_and_author_entity_order(tmp_path):
    lib = Lib(tmp_path)
    lib.book("x2.epub", title="Druga", cycle="Saga Testowa", number="2", book_type="Fantastyka",
             author="Anna Zielińska; Piotr Drugi")
    lib.book("x10.epub", title="Dziesiąta", cycle="Saga Testowa", number="10", book_type="Fantastyka",
             author="Anna Zielińska")
    lib.book("solo.epub", title="Solo", author=None)
    entries, _ = _plan(lib, lang="pl")
    assert [e.name for e in entries] == ["Bez kategorii/Nieznany autor/Solo.epub",
                                         "Fantastyka/Anna Zielińska/Saga Testowa/02 - Druga.epub",
                                         "Fantastyka/Anna Zielińska/Saga Testowa/10 - Dziesiąta.epub"]


# --- the ZIP ----------------------------------------------------------------------------------------------------------

def _entries(tmp_path, sizes):
    out, blobs = [], {}
    for i, size in enumerate(sizes):
        data = os.urandom(size)
        p = tmp_path / f"f{i}.bin"
        p.write_bytes(data)
        name = f"Kategoria/Autor/Tytuł {i} żółć.epub"
        out.append(Entry(name=name, path=str(p), size=size, mtime=os.stat(p).st_mtime, comic_id=i))
        blobs[name] = data
    return out, blobs


def test_stream_opens_with_zipfile_byte_identical_and_exact_length(tmp_path):
    entries, blobs = _entries(tmp_path, [0, 1, 5000, 3 * 1024 * 1024 + 7])
    stream = ZipStream(entries, chunk=64 * 1024)
    body = b"".join(stream)
    assert len(body) == stream.length
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        assert zf.testzip() is None
        assert zf.namelist() == list(blobs)
        for info in zf.infolist():
            assert info.flag_bits & 0x800 and info.compress_type == zipfile.ZIP_STORED
            assert zf.read(info) == blobs[info.filename]  # byte for byte: KOSync "Binary" matching still works


def test_zip64_layout(tmp_path, monkeypatch):
    """The real switch is 4 GiB; a lower one checks the ZIP64 records (entry sizes, offsets, end of archive)."""
    monkeypatch.setattr(book_export, "_LIMIT", 4000)
    monkeypatch.setattr(book_export, "_COUNT_LIMIT", 3)
    entries, blobs = _entries(tmp_path, [100, 5000, 200, 6000])
    stream = ZipStream(entries)
    body = b"".join(stream)
    assert len(body) == stream.length
    assert b"PK\x06\x06" in body and b"PK\x06\x07" in body
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        assert zf.testzip() is None
        assert {i.filename: zf.read(i) for i in zf.infolist()} == blobs


def test_file_changed_mid_stream_stops(tmp_path):
    entries, _ = _entries(tmp_path, [100, 200])
    stream = iter(ZipStream(entries))
    next(stream)
    with open(entries[1].path, "ab") as f:
        f.write(b"more")
    with pytest.raises(RuntimeError, match=book_export.NOT_IN_PLAN):
        list(stream)
    entries, _ = _entries(tmp_path, [100, 200])
    os.remove(entries[1].path)
    with pytest.raises(RuntimeError):
        list(ZipStream(entries))


# --- the endpoint -----------------------------------------------------------------------------------------------------

def test_endpoint_streams_zip_for_any_signed_in_user(tmp_path, monkeypatch):
    from app.main import app

    lib = Lib(tmp_path)
    _, epub = lib.book("e.epub", title="Ewa", cycle="Cykl", number="1", book_type="IT")
    _, mobi = lib.book("m.mobi", title="Mobi")
    monkeypatch.setattr(book_export, "_books_libraries", lambda db: [lib.id])
    _user("export-plain", "export-pass-2")
    with TestClient(app) as client:
        assert client.get("/api/books/export.zip").status_code == 401
        _signed_in(client, "export-plain", "export-pass-2")  # not an admin: single files are open to everyone too
        r = client.get("/api/books/export.zip?lang=pl")
        assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
        assert r.headers["content-disposition"] == \
            f'attachment; filename="RealLibrary-ksiazki-{date.today().isoformat()}.zip"'
        assert int(r.headers["content-length"]) == len(r.content)
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            assert {i.filename: zf.read(i) for i in zf.infolist()} == {
                "IT/Jan Testowy/Cykl/01 - Ewa.epub": epub, "Bez kategorii/Jan Testowy/Mobi.mobi": mobi}

        r = client.get("/api/books/export.zip?lang=pl&only_epub=1")
        assert "ksiazki-epub-" in r.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            assert zf.namelist() == ["IT/Jan Testowy/Cykl/01 - Ewa.epub"]

        s = client.get("/api/books/export/summary?lang=en").json()
        assert s["epub"]["books"] == 1 and s["epub"]["skipped_no_epub"] == 1 and s["epub"]["bytes"] == len(epub)
        assert s["epub"]["file_name"].startswith("RealLibrary-books-epub-")
        assert s["all"]["books"] == 2 and s["all"]["bytes"] == len(epub) + len(mobi)
